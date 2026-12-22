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
/* eslint camelcase: 0 */
import { ActionCreators as UndoActionCreators } from 'redux-undo';
import rison from 'rison';
import {
  ensureIsArray,
  isFeatureEnabled,
  FeatureFlag,
  getLabelsColorMap,
  SupersetClient,
  getErrorText,
  getClientErrorObject,
  getCategoricalSchemeRegistry,
  JsonObject,
  DatasourceType,
  type ClientErrorObject,
  type AgGridChartState,
} from '@superset-ui/core';
import type { TimeRangeAdjustment } from 'src/components/TimeRangeAdjustmentList/types';
import {
  addChart,
  removeChart,
  refreshChart,
} from 'src/components/Chart/chartAction';
import { logging } from '@apache-superset/core/utils';
import { t } from '@apache-superset/core/translation';
import { chart as initChart } from 'src/components/Chart/chartReducer';
import { applyDefaultFormData } from 'src/explore/store';
import {
  SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
  SAVE_TYPE_OVERWRITE,
  SAVE_TYPE_OVERWRITE_CONFIRMED,
} from 'src/dashboard/util/constants';
import {
  getCrossFiltersConfiguration,
  isCrossFiltersEnabled,
} from 'src/dashboard/util/crossFilters';
import {
  addSuccessToast,
  addWarningToast,
  addDangerToast,
} from 'src/components/MessageToasts/actions';
import serializeActiveFilterValues from 'src/dashboard/util/serializeActiveFilterValues';
import serializeFilterScopes from 'src/dashboard/util/serializeFilterScopes';
import { shouldAutoRefreshSkipChart } from 'src/dashboard/util/charts/isChartLoading';
import { getActiveFilters } from 'src/dashboard/util/activeDashboardFilters';
import getSaveRefusalReason from 'src/dashboard/util/getSaveRefusalReason';
import getCopyRefreshAdjustment from 'src/dashboard/util/getCopyRefreshAdjustment';
import { parseDashboardMetadata } from 'src/dashboard/util/dashboardMetadata';
import { selectIsDashboardVersionPreviewActive } from 'src/features/versionHistory/reducer';
import { safeStringify } from 'src/utils/safeStringify';
import { logEvent } from 'src/logger/actions';
import { LOG_ACTIONS_CONFIRM_OVERWRITE_DASHBOARD_METADATA } from 'src/logger/LogUtils';
import { isEqual } from 'lodash-es';
import { navigateWithState, navigateTo } from 'src/utils/navigationUtils';
import type { AnyAction } from 'redux';
import type { ThunkDispatch } from 'redux-thunk';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import type { DashboardChartStates } from 'src/dashboard/types/chartState';
import { nanoid } from 'nanoid';
// Written out rather than through `announceIfDeferred`: both save
// handlers below settle editor state first, and the announce has to
// come after that, so the order is worth keeping visible here.
import {
  announceDeferred,
  read as readDeferredWrite,
} from 'src/core/deferredWrites';
import { UPDATE_COMPONENTS_PARENTS_LIST } from './dashboardLayout';
import {
  dashboardInfoChanged,
  SAVE_CHART_CONFIG_COMPLETE,
  provenSemanticDatasets,
  replaceDashboardSemanticDatasets,
} from './dashboardInfo';
import { fetchDatasourceMetadata, setDatasources } from './datasources';
import { updateDirectPathToFilter } from './dashboardFilters';
import { SET_IN_SCOPE_STATUS_OF_FILTERS } from './nativeFilters';
import { refetchTimeRangeLimitsAfterSave } from './timeRangeLimits';
import getOverwriteItems from '../util/getOverwriteItems';
import {
  getRefreshSettingsBaseline,
  getStaleRefreshPolicyMessage,
  mergeStoredPolicy,
  omitUnchangedRefreshSettings,
  isStaleLooserRefreshPolicy,
  POLICY_KEY,
} from '../components/RefreshFrequency/refreshPolicy';
import {
  parseJsonObject,
  selectAdminRefreshIntervals,
  selectAdminRefreshLimit,
} from '../components/PropertiesModal/hooks/useRefreshPolicy';
import {
  applyColors,
  enforceSharedLabelsColorsArray,
  isLabelsColorMapSynced,
  getColorSchemeDomain,
  getColorNamespace,
  getFreshLabelsColorMapEntries,
  getFreshSharedLabels,
  getDynamicLabelsColors,
} from '../../utils/colorScheme';
import type { DashboardState, GetState, RootState, Slice } from '../types';

// Dashboard dispatch type. The base ThunkDispatch handles dashboard-specific
// thunks. The intersection with a generic function-accepting overload allows
// dispatching thunks from other modules (e.g. chart actions) whose RootState
// type differs from the dashboard RootState. At runtime the Redux store
// satisfies all module state shapes.
interface AppDispatch extends ThunkDispatch<RootState, undefined, AnyAction> {
  <R>(asyncAction: (...args: never[]) => R): R;
}

// ---------------------------------------------------------------------------
// Simple action creators
// ---------------------------------------------------------------------------

export const TOGGLE_NATIVE_FILTERS_BAR = 'TOGGLE_NATIVE_FILTERS_BAR';

interface ToggleNativeFiltersBarAction {
  type: typeof TOGGLE_NATIVE_FILTERS_BAR;
  isOpen: boolean;
}

export function toggleNativeFiltersBar(
  isOpen: boolean,
): ToggleNativeFiltersBarAction {
  return { type: TOGGLE_NATIVE_FILTERS_BAR, isOpen };
}

export const SET_UNSAVED_CHANGES = 'SET_UNSAVED_CHANGES';

interface SetUnsavedChangesAction {
  type: typeof SET_UNSAVED_CHANGES;
  payload: { hasUnsavedChanges: boolean };
}

export function setUnsavedChanges(
  hasUnsavedChanges: boolean,
): SetUnsavedChangesAction {
  return { type: SET_UNSAVED_CHANGES, payload: { hasUnsavedChanges } };
}

export const ADD_SLICE = 'ADD_SLICE';

interface AddSliceAction {
  type: typeof ADD_SLICE;
  slice: Slice;
}

export function addSlice(slice: Slice): AddSliceAction {
  return { type: ADD_SLICE, slice };
}

export const REMOVE_SLICE = 'REMOVE_SLICE';

interface RemoveSliceAction {
  type: typeof REMOVE_SLICE;
  sliceId: number;
}

export function removeSlice(sliceId: number): RemoveSliceAction {
  return { type: REMOVE_SLICE, sliceId };
}

export const TOGGLE_FAVE_STAR = 'TOGGLE_FAVE_STAR';

interface ToggleFaveStarAction {
  type: typeof TOGGLE_FAVE_STAR;
  isStarred: boolean;
}

export function toggleFaveStar(isStarred: boolean): ToggleFaveStarAction {
  return { type: TOGGLE_FAVE_STAR, isStarred };
}

export function fetchFaveStar(id: number) {
  return function fetchFaveStarThunk(
    dispatch: AppDispatch,
    getState: GetState,
  ) {
    return SupersetClient.get({
      endpoint: `/api/v1/dashboard/favorite_status/?q=${rison.encode([id])}`,
    })
      .then(({ json }: { json: JsonObject }) => {
        // Only update state if this is still the current dashboard
        // This prevents stale responses from affecting the UI after navigation
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          dispatch(
            toggleFaveStar(!!(json?.result as JsonObject[])?.[0]?.value),
          );
        }
      })
      .catch(error => {
        // A 404 means the favorite status isn't available to this user (a
        // non-editor viewing a draft dashboard, or a dashboard deleted after
        // navigation); swallow it silently instead of alarming them.
        if (error instanceof Response && error.status === 404) {
          return;
        }
        // Only show the error if this is still the current dashboard (prevents
        // toasts for dashboards the user already navigated away from).
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          dispatch(
            addDangerToast(
              t(
                'There was an issue fetching the favorite status of this dashboard.',
              ),
            ),
          );
        }
      });
  };
}

export function saveFaveStar(id: number, isStarred: boolean) {
  return function saveFaveStarThunk(dispatch: AppDispatch, getState: GetState) {
    const endpoint = `/api/v1/dashboard/${id}/favorites/`;
    const apiCall = isStarred
      ? SupersetClient.delete({
          endpoint,
        })
      : SupersetClient.post({ endpoint });

    return apiCall
      .then(() => {
        // Only update state if this is still the current dashboard
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          dispatch(toggleFaveStar(!isStarred));
        }
      })
      .catch(() => {
        // Only show error if this is still the current dashboard
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          dispatch(
            addDangerToast(t('There was an issue favoriting this dashboard.')),
          );
        }
      });
  };
}

export const TOGGLE_PUBLISHED = 'TOGGLE_PUBLISHED';

interface TogglePublishedAction {
  type: typeof TOGGLE_PUBLISHED;
  isPublished: boolean;
}

export function togglePublished(isPublished: boolean): TogglePublishedAction {
  return { type: TOGGLE_PUBLISHED, isPublished };
}

export function savePublished(
  id: number,
  isPublished: boolean,
): (dispatch: AppDispatch, getState: GetState) => Promise<void> {
  return function savePublishedThunk(
    dispatch: AppDispatch,
    getState: GetState,
  ): Promise<void> {
    return SupersetClient.put({
      endpoint: `/api/v1/dashboard/${id}`,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        published: isPublished,
      }),
    })
      .then((response: JsonObject) => {
        // Only update state if this is still the current dashboard
        // This prevents stale responses from affecting the UI after navigation
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          // Held, so the dashboard is still as published as it was. Saying
          // otherwise would be wrong twice: the sentence, and a toggle moved
          // to a state the server did not accept.
          const deferred = readDeferredWrite(response);
          if (deferred) {
            dispatch(addSuccessToast(deferred.message));
            announceDeferred(deferred);
            return;
          }
          dispatch(
            addSuccessToast(
              isPublished
                ? t('This dashboard is now published')
                : t('This dashboard is now hidden'),
            ),
          );
          dispatch(togglePublished(isPublished));
        }
      })
      .catch(async (response: Response) => {
        const { error } = await getClientErrorObject(response);
        // Only show error if this is still the current dashboard
        const currentId = getState().dashboardInfo?.id;
        if (currentId === id) {
          dispatch(
            addDangerToast(
              error && error !== 'Forbidden'
                ? error
                : t('You do not have permissions to edit this dashboard.'),
            ),
          );
        }
      });
  };
}

export const TOGGLE_EXPAND_SLICE = 'TOGGLE_EXPAND_SLICE';

interface ToggleExpandSliceAction {
  type: typeof TOGGLE_EXPAND_SLICE;
  sliceId: number;
}

export function toggleExpandSlice(sliceId: number): ToggleExpandSliceAction {
  return { type: TOGGLE_EXPAND_SLICE, sliceId };
}

export const SET_EDIT_MODE = 'SET_EDIT_MODE';

interface SetEditModeAction {
  type: typeof SET_EDIT_MODE;
  editMode: boolean;
}

export function setEditMode(editMode: boolean): SetEditModeAction {
  return { type: SET_EDIT_MODE, editMode };
}

export const REQUEST_PROPERTIES_MODAL = 'REQUEST_PROPERTIES_MODAL';

interface RequestPropertiesModalAction {
  type: typeof REQUEST_PROPERTIES_MODAL;
  section: string | null;
}

/**
 * Asks the dashboard header to open Dashboard properties at `section`,
 * entering edit mode first when needed.
 */
export function openPropertiesModal(
  section: string,
): RequestPropertiesModalAction {
  return { type: REQUEST_PROPERTIES_MODAL, section };
}

export function propertiesModalRequestHandled(): RequestPropertiesModalAction {
  return { type: REQUEST_PROPERTIES_MODAL, section: null };
}

export const ON_CHANGE = 'ON_CHANGE';

interface OnChangeAction {
  type: typeof ON_CHANGE;
}

export function onChange(): OnChangeAction {
  return { type: ON_CHANGE };
}

export const ON_SAVE = 'ON_SAVE';

interface OnSaveAction {
  type: typeof ON_SAVE;
  lastModifiedTime: number;
}

export function onSave(lastModifiedTime: number): OnSaveAction {
  return { type: ON_SAVE, lastModifiedTime };
}

export const SET_REFRESH_FREQUENCY = 'SET_REFRESH_FREQUENCY';

interface SetRefreshFrequencyAction {
  type: typeof SET_REFRESH_FREQUENCY;
  refreshFrequency: number;
  isPersistent: boolean;
}

export function setRefreshFrequency(
  refreshFrequency: number,
  isPersistent = false,
): SetRefreshFrequencyAction {
  return { type: SET_REFRESH_FREQUENCY, refreshFrequency, isPersistent };
}

export function saveDashboardRequestSuccess(
  lastModifiedTime: number,
): (dispatch: AppDispatch) => void {
  return (dispatch: AppDispatch) => {
    dispatch(onSave(lastModifiedTime));
    // clear layout undo history
    dispatch(UndoActionCreators.clearHistory());
  };
}

export const SET_OVERRIDE_CONFIRM = 'SET_OVERRIDE_CONFIRM';

interface SetOverrideConfirmAction {
  type: typeof SET_OVERRIDE_CONFIRM;
  overwriteConfirmMetadata: DashboardState['overwriteConfirmMetadata'];
}

export function setOverrideConfirm(
  overwriteConfirmMetadata: DashboardState['overwriteConfirmMetadata'],
): SetOverrideConfirmAction {
  return {
    type: SET_OVERRIDE_CONFIRM,
    overwriteConfirmMetadata,
  };
}

export const SET_COPY_REFRESH_ADJUST = 'SET_COPY_REFRESH_ADJUST';

interface SetCopyRefreshAdjustAction {
  type: typeof SET_COPY_REFRESH_ADJUST;
  copyRefreshAdjustMetadata: DashboardState['copyRefreshAdjustMetadata'];
}

export function setCopyRefreshAdjust(
  copyRefreshAdjustMetadata: DashboardState['copyRefreshAdjustMetadata'],
): SetCopyRefreshAdjustAction {
  return {
    type: SET_COPY_REFRESH_ADJUST,
    copyRefreshAdjustMetadata,
  };
}

export const SET_COPY_ADJUST_CONFIRM = 'SET_COPY_ADJUST_CONFIRM';

interface SetCopyAdjustConfirmAction {
  type: typeof SET_COPY_ADJUST_CONFIRM;
  copyAdjustConfirmMetadata: DashboardState['copyAdjustConfirmMetadata'];
}

export function setCopyAdjustConfirm(
  copyAdjustConfirmMetadata: DashboardState['copyAdjustConfirmMetadata'],
): SetCopyAdjustConfirmAction {
  return {
    type: SET_COPY_ADJUST_CONFIRM,
    copyAdjustConfirmMetadata,
  };
}

export const SAVE_DASHBOARD_STARTED = 'SAVE_DASHBOARD_STARTED';

interface SaveDashboardStartedAction {
  type: typeof SAVE_DASHBOARD_STARTED;
}

export function saveDashboardStarted(): SaveDashboardStartedAction {
  return { type: SAVE_DASHBOARD_STARTED };
}

export const SAVE_DASHBOARD_FINISHED = 'SAVE_DASHBOARD_FINISHED';

interface SaveDashboardFinishedAction {
  type: typeof SAVE_DASHBOARD_FINISHED;
}

export function saveDashboardFinished(): SaveDashboardFinishedAction {
  return { type: SAVE_DASHBOARD_FINISHED };
}

export const SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE =
  'SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE';
export const SET_DASHBOARD_LABELS_COLORMAP_SYNCED =
  'SET_DASHBOARD_LABELS_COLORMAP_SYNCED';
export const SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCABLE =
  'SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCABLE';
export const SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED =
  'SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED';

interface SetDashboardLabelsColorMapSyncAction {
  type: typeof SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE;
}

interface SetDashboardLabelsColorMapSyncedAction {
  type: typeof SET_DASHBOARD_LABELS_COLORMAP_SYNCED;
}

interface SetDashboardSharedLabelsColorsSyncAction {
  type: typeof SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCABLE;
}

interface SetDashboardSharedLabelsColorsSyncedAction {
  type: typeof SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED;
}

export function setDashboardLabelsColorMapSync(): SetDashboardLabelsColorMapSyncAction {
  return { type: SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE };
}

export function setDashboardLabelsColorMapSynced(): SetDashboardLabelsColorMapSyncedAction {
  return { type: SET_DASHBOARD_LABELS_COLORMAP_SYNCED };
}

export function setDashboardSharedLabelsColorsSync(): SetDashboardSharedLabelsColorsSyncAction {
  return { type: SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCABLE };
}

export function setDashboardSharedLabelsColorsSynced(): SetDashboardSharedLabelsColorsSyncedAction {
  return { type: SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED };
}

export const setDashboardMetadata =
  (updatedMetadata: JsonObject) =>
  async (dispatch: AppDispatch, getState: GetState): Promise<void> => {
    const { dashboardInfo } = getState();
    dispatch(
      dashboardInfoChanged({
        metadata: {
          ...dashboardInfo?.metadata,
          ...updatedMetadata,
        },
      }),
    );
  };

// ---------------------------------------------------------------------------
// saveDashboardRequest
// ---------------------------------------------------------------------------

interface DashboardSaveData extends JsonObject {
  certified_by?: string;
  certification_details?: string;
  css?: string;
  dashboard_title?: string;
  editors?: { id: number }[] | number[];
  viewers?: { id: number }[] | number[];
  slug?: string | null;
  tags?: JsonObject[];
  metadata?: JsonObject;
  positions?: JsonObject;
  duplicate_slices?: boolean;
  theme_id?: number | null;
}

export function saveDashboardRequest(
  data: DashboardSaveData,
  id: number,
  saveType: string,
  timeRangeAdjustmentsFingerprint?: string,
): (dispatch: AppDispatch, getState: GetState) => Promise<JsonObject | void> {
  return (dispatch: AppDispatch, getState: GetState) => {
    dispatch({ type: UPDATE_COMPONENTS_PARENTS_LIST });
    dispatch(saveDashboardStarted());

    const { dashboardFilters, dashboardLayout } = getState();
    const layout = dashboardLayout.present;
    Object.values(dashboardFilters).forEach((filter: JsonObject) => {
      const { chartId } = filter;
      const componentId = (filter.directPathToFilter as string[])
        .slice()
        .pop() as string;
      const directPathToFilter = (layout[componentId]?.parents || []).slice();
      directPathToFilter.push(componentId);
      dispatch(updateDirectPathToFilter(chartId as number, directPathToFilter));
    });
    // serialize selected values for each filter field, grouped by filter id
    const serializedFilters = serializeActiveFilterValues(getActiveFilters());
    // serialize filter scope for each filter field, grouped by filter id
    const serializedFilterScopes = serializeFilterScopes(dashboardFilters);
    const {
      certified_by,
      certification_details,
      css,
      dashboard_title,
      editors,
      viewers,
      slug,
      description,
      tags,
    } = data;

    const hasId = (item: JsonObject): boolean => item.id !== undefined;
    const metadataCrossFiltersEnabled = data.metadata?.cross_filters_enabled;
    const colorScheme = data.metadata?.color_scheme as string | undefined;
    const customLabelsColor = (data.metadata?.label_colors || {}) as Record<
      string,
      string
    >;
    const sharedLabelsColor = enforceSharedLabelsColorsArray(
      data.metadata?.shared_label_colors,
    );
    const overwrite = [
      SAVE_TYPE_OVERWRITE,
      SAVE_TYPE_OVERWRITE_CONFIRMED,
    ].includes(saveType);
    const cleanedData: JsonObject = {
      ...data,
      ...('positions' in data && { positions: layout }),
      ...(certified_by !== undefined && {
        certified_by,
        certification_details: certified_by
          ? (certification_details ?? '')
          : '',
      }),
      css: css || '',
      dashboard_title: dashboard_title || t('[ untitled dashboard ]'),
      editors: ensureIsArray(editors as JsonObject[]).map((o: JsonObject) =>
        hasId(o) ? o.id : o,
      ),
      // omit when not provided so the backend leaves viewers untouched
      ...(viewers != null && {
        viewers: ensureIsArray(viewers as JsonObject[]).map((o: JsonObject) =>
          hasId(o) ? o.id : o,
        ),
      }),
      slug: slug || null,
      description: description || null,
      tags: !isFeatureEnabled(FeatureFlag.TaggingSystem)
        ? undefined
        : ensureIsArray((tags || []) as JsonObject[]).map((r: JsonObject) =>
            hasId(r) ? r.id : r,
          ),
      metadata: {
        ...data.metadata,
        // A legacy null is not a valid REST integer. Leave it stored on
        // overwrite and start a policy-free copy with refresh disabled.
        ...(data.metadata?.refresh_frequency === null &&
          data.metadata[POLICY_KEY] == null && {
            refresh_frequency: overwrite ? undefined : 0,
          }),
        ...(data.metadata?.positions && { positions: layout }),
        color_namespace: getColorNamespace(
          data.metadata?.color_namespace as string | undefined,
        ),
        color_scheme: colorScheme || '',
        color_scheme_domain: colorScheme
          ? getColorSchemeDomain(colorScheme)
          : [],
        expanded_slices: data.metadata?.expanded_slices || {},
        expand_all_slices: data.metadata?.expand_all_slices || false,
        label_colors: customLabelsColor,
        shared_label_colors: getFreshSharedLabels(sharedLabelsColor),
        map_label_colors: getFreshLabelsColorMapEntries(customLabelsColor),
        timed_refresh_immune_slices:
          data.metadata?.timed_refresh_immune_slices || [],
        // cross-filters should be enabled by default
        cross_filters_enabled: isCrossFiltersEnabled(
          metadataCrossFiltersEnabled as boolean | undefined,
        ),
      },
    };

    const handleChartConfiguration = () => {
      const {
        dashboardLayout: currentDashboardLayout,
        charts,
        dashboardInfo: { metadata },
      } = getState();
      return getCrossFiltersConfiguration(
        currentDashboardLayout.present,
        metadata,
        charts,
      );
    };

    const onCopySuccess = (response: JsonObject): JsonObject => {
      // Nothing was copied, so there is no new dashboard to go to. The
      // optional chaining below keeps this from throwing, which is why it
      // reads as a success: the redirect just builds `/dashboard/undefined/`.
      const heldCopy = readDeferredWrite(response);
      if (heldCopy) {
        dispatch(saveDashboardFinished());
        dispatch(addSuccessToast(heldCopy.message));
        announceDeferred(heldCopy);
        return response;
      }
      const lastModifiedTime = (response.json as JsonObject).result
        ?.last_modified_time as number;
      if (lastModifiedTime) {
        dispatch(saveDashboardRequestSuccess(lastModifiedTime));
      }
      dispatch(saveDashboardFinished());
      navigateTo(`/dashboard/${(response.json as JsonObject).result?.id}/`);
      dispatch(addSuccessToast(t('This dashboard was saved successfully.')));
      return response;
    };

    const onUpdateSuccess = async (
      response: JsonObject,
      prechecked?: Record<string, unknown>,
    ): Promise<JsonObject> => {
      // A write the server accepted without applying. The body carries no
      // updated dashboard to sync local state from, and what viewers see is
      // unchanged. `Response.ok` is true for a 202, so without this the
      // success path below reads a `result` that is not there.
      const deferred = readDeferredWrite(response);
      if (deferred) {
        dispatch(saveDashboardFinished());
        // Held, not lost: whoever deferred the write has the work. Leaving
        // the dashboard dirty invites a second save, which is a second held
        // write for the same edit.
        dispatch(setUnsavedChanges(false));
        // The holder's own sentence. Only they know what happens next.
        dispatch(addSuccessToast(deferred.message));
        dispatch(setOverrideConfirm(undefined));
        // Said last, once the state above is settled: a listener reads the
        // store, so announcing mid-sequence publishes a half-applied state.
        announceDeferred(deferred);
        return response;
      }
      const updatedDashboard = (response.json as JsonObject)
        .result as JsonObject;
      const lastModifiedTime = (response.json as JsonObject)
        .last_modified_time as number;
      // A successful save can change the source schema. Until its response
      // arrives, the previous snapshot cannot prove an axis is non-temporal.
      const requestId = nanoid();
      dispatch(replaceDashboardSemanticDatasets(id, null, requestId, true));
      SupersetClient.get({
        endpoint: `/api/v1/dashboard/${id}/datasets`,
        headers: { 'Content-Type': 'application/json' },
      })
        .then(({ json }: { json: JsonObject }) => {
          const datasources = json?.result;
          dispatch(
            replaceDashboardSemanticDatasets(
              id,
              provenSemanticDatasets(datasources),
              requestId,
            ),
          );
          if (Array.isArray(datasources) && datasources.length) {
            dispatch(
              setDatasources(
                datasources as Parameters<typeof setDatasources>[0],
              ),
            );
          }
        })
        .catch((error: Error) => {
          // A settled failure has no proven columns, but must release queries
          // waiting for this refresh. Keep the request-id guard for late replies.
          dispatch(replaceDashboardSemanticDatasets(id, [], requestId));
          logging.error('Error fetching dashboard datasets:', error);
        });
      if (updatedDashboard.json_metadata) {
        const parsedMetadata: JsonObject = parseDashboardMetadata(
          updatedDashboard.json_metadata as string,
        );
        const { refreshSettingsBaseline } = getState().dashboardInfo;
        if (
          refreshSettingsBaseline ||
          Object.hasOwn(parsedMetadata, POLICY_KEY)
        ) {
          // PUT echoes the request. Only a read-back includes omitted values
          // merged under the lock, including changes by another owner.
          const known = prechecked
            ? getRefreshSettingsBaseline(prechecked)
            : refreshSettingsBaseline;
          let saved = getRefreshSettingsBaseline({
            ...known,
            ...parsedMetadata,
          });
          if (
            isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) &&
            Object.hasOwn(parsedMetadata, POLICY_KEY)
          ) {
            saved.auto_refresh_policy = mergeStoredPolicy(
              parsedMetadata[POLICY_KEY] ?? undefined,
              known?.auto_refresh_policy,
            );
          }
          try {
            const { json } = await SupersetClient.get({
              endpoint: `/api/v1/dashboard/${id}?q=${rison.encode({ columns: ['json_metadata'] })}`,
            });
            const metadata =
              json.result?.json_metadata &&
              parseJsonObject(json.result.json_metadata);
            if (metadata) saved = getRefreshSettingsBaseline(metadata);
          } catch (error) {
            // The write succeeded. Retain the last known values for omissions.
            logging.error('Error fetching saved dashboard settings:', error);
          }
          if (getState().dashboardInfo.id !== id) return response;
          dispatch(setDashboardMetadata({ ...parsedMetadata, ...saved }));
          dispatch(dashboardInfoChanged({ refreshSettingsBaseline: saved }));
        } else {
          dispatch(setDashboardMetadata(parsedMetadata));
        }
        dispatch(
          refetchTimeRangeLimitsAfterSave(
            id,
            parsedMetadata.time_range_limits as JsonObject | undefined,
          ),
        );
        if (parsedMetadata.chart_configuration) {
          dispatch({
            type: SAVE_CHART_CONFIG_COMPLETE,
            chartConfiguration: parsedMetadata.chart_configuration,
          });
        }
        if (parsedMetadata.native_filter_configuration) {
          dispatch({
            type: SET_IN_SCOPE_STATUS_OF_FILTERS,
            filterConfig: parsedMetadata.native_filter_configuration,
          });
        }
      }
      if (lastModifiedTime) {
        dispatch(saveDashboardRequestSuccess(lastModifiedTime));
      }
      dispatch(saveDashboardFinished());
      // Redirect using the slug from the update response, not the raw
      // submitted slug. The backend sanitizes reserved URL characters out of
      // the slug (BaseDashboardSchema.post_load strips `[^\w\-]`), so the raw
      // slug can differ from what was persisted and would build a malformed
      // URL on first render. Fall back to the id when the response has no slug.
      const updatedSlug = updatedDashboard.slug as string | null | undefined;
      navigateWithState(`/dashboard/${updatedSlug || id}/`, {
        event: 'dashboard_properties_changed',
      });

      dispatch(addSuccessToast(t('This dashboard was saved successfully.')));
      dispatch(setOverrideConfirm(undefined));
      return response;
    };

    const onError = async (response: Response): Promise<void> => {
      logging.error(response);
      const errorText = await getErrorText(response, 'dashboard');
      dispatch(saveDashboardFinished());
      dispatch(addDangerToast(errorText));
    };

    if (overwrite) {
      const { chartConfiguration, globalChartConfiguration } =
        handleChartConfiguration();
      const policyGuard = isFeatureEnabled(FeatureFlag.AutoRefreshPolicy);
      const {
        dashboardInfo: { refreshSettingsBaseline: baseline },
        dashboardState: { shouldPersistRefreshFrequency },
      } = getState();
      const overwriteMetadata = baseline
        ? omitUnchangedRefreshSettings(
            cleanedData.metadata as JsonObject,
            baseline,
            shouldPersistRefreshFrequency,
            policyGuard ? selectAdminRefreshLimit(getState()) : undefined,
          )
        : (cleanedData.metadata as JsonObject);
      const updatedDashboard: JsonObject =
        saveType === SAVE_TYPE_OVERWRITE_CONFIRMED
          ? data
          : {
              certified_by: cleanedData.certified_by,
              certification_details: cleanedData.certification_details,
              css: cleanedData.css,
              dashboard_title: cleanedData.dashboard_title,
              slug: cleanedData.slug,
              description: cleanedData.description,
              editors: cleanedData.editors,
              ...(cleanedData.viewers != null && {
                viewers: cleanedData.viewers,
              }),
              tags: cleanedData.tags || [],
              theme_id: cleanedData.theme_id,
              json_metadata: safeStringify({
                ...overwriteMetadata,
                default_filters: safeStringify(serializedFilters),
                filter_scopes: serializedFilterScopes,
                chart_configuration: chartConfiguration,
                global_chart_configuration: globalChartConfiguration,
              }),
            };

      const updateDashboard = async (
        stored?: Record<string, unknown>,
      ): Promise<JsonObject | void> => {
        try {
          const response = await SupersetClient.put({
            endpoint: `/api/v1/dashboard/${id}`,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(updatedDashboard),
          });
          return await onUpdateSuccess(response, stored);
        } catch (error) {
          return onError(error as Response);
        }
      };

      const sentMetadata =
        parseJsonObject(updatedDashboard.json_metadata as string) ?? {};
      const checksPolicy =
        policyGuard && !!baseline && Object.hasOwn(sentMetadata, POLICY_KEY);
      const refusesStalePolicy = (
        stored?: Record<string, unknown>,
      ): boolean => {
        if (!checksPolicy) {
          return false;
        }
        const state = getState();
        if (
          !isStaleLooserRefreshPolicy(
            sentMetadata[POLICY_KEY],
            stored?.[POLICY_KEY],
            baseline?.auto_refresh_policy,
            selectAdminRefreshIntervals(state),
            selectAdminRefreshLimit(state),
          )
        ) {
          return false;
        }
        dispatch(saveDashboardFinished());
        dispatch(addDangerToast(getStaleRefreshPolicyMessage()));
        return true;
      };

      const confirmDiff =
        isFeatureEnabled(FeatureFlag.ConfirmDashboardDiff) &&
        saveType !== SAVE_TYPE_OVERWRITE_CONFIRMED;
      if (!confirmDiff && !checksPolicy) return updateDashboard();

      return SupersetClient.get({
        endpoint: `/api/v1/dashboard/${id}`,
      })
        .then((response: JsonObject) => {
          const dashboard = (response.json as JsonObject).result as JsonObject;
          const stored =
            dashboard.json_metadata != null
              ? parseJsonObject(dashboard.json_metadata as string)
              : undefined;
          if (refusesStalePolicy(stored)) {
            return undefined;
          }
          if (!confirmDiff) return updateDashboard(stored);
          const overwriteConfirmItems = getOverwriteItems(
            dashboard,
            updatedDashboard,
          );
          if (overwriteConfirmItems.length === 0) {
            return updateDashboard(stored);
          }
          dispatch(
            setOverrideConfirm({
              updatedAt: dashboard.changed_on as string,
              updatedBy: dashboard.changed_by_name as string,
              overwriteConfirmItems:
                overwriteConfirmItems as DashboardState['overwriteConfirmMetadata'] extends
                  | { overwriteConfirmItems: infer I }
                  | undefined
                  ? I
                  : never,
              dashboardId: id,
              data: updatedDashboard,
            }),
          );
          dispatch(
            logEvent(LOG_ACTIONS_CONFIRM_OVERWRITE_DASHBOARD_METADATA, {
              dashboard_id: id,
              items: overwriteConfirmItems,
            }),
          );
          dispatch(addDangerToast(t('Please confirm the overwrite values.')));
          return undefined;
        })
        .catch(onError);
    }
    // changing the data as the endpoint requires
    if (
      'positions' in cleanedData &&
      !('positions' in (cleanedData.metadata as JsonObject))
    ) {
      (cleanedData.metadata as JsonObject).positions = cleanedData.positions;
    }
    (cleanedData.metadata as JsonObject).default_filters =
      safeStringify(serializedFilters);
    (cleanedData.metadata as JsonObject).filter_scopes = serializedFilterScopes;
    // Send the cross-filter configuration with the copy itself. Saving it
    // after the copy would write to the source dashboard, since that is
    // still the one held in dashboardInfo, and bump its changed_on/changed_by.
    const { chartConfiguration, globalChartConfiguration } =
      handleChartConfiguration();
    (cleanedData.metadata as JsonObject).chart_configuration =
      chartConfiguration;
    (cleanedData.metadata as JsonObject).global_chart_configuration =
      globalChartConfiguration;
    const { refreshSettingsBaseline: baseline } = getState().dashboardInfo;
    // With enforcement disabled, let merging copies inherit untouched raw
    // values. A browser may have rounded numbers in a legacy policy.
    const copyMetadata =
      !isFeatureEnabled(FeatureFlag.AutoRefreshPolicy) && baseline
        ? omitUnchangedRefreshSettings(
            cleanedData.metadata as JsonObject,
            baseline,
            getState().dashboardState.shouldPersistRefreshFrequency,
          )
        : cleanedData.metadata;
    const copyPayload = {
      dashboard_title: cleanedData.dashboard_title,
      css: cleanedData.css,
      duplicate_slices: cleanedData.duplicate_slices,
      json_metadata: JSON.stringify(copyMetadata),
      ...(timeRangeAdjustmentsFingerprint !== undefined && {
        adjust_time_ranges: true,
        time_range_adjustments_fingerprint: timeRangeAdjustmentsFingerprint,
      }),
    };

    return SupersetClient.post({
      endpoint: `/api/v1/dashboard/${id}/copy/`,
      jsonPayload: copyPayload,
    })
      .then(response => onCopySuccess(response))
      .catch(async response => {
        const { parsed, adjustment } = await getCopyRefreshAdjustment(response);
        if (adjustment) {
          dispatch(saveDashboardFinished());
          dispatch(
            setCopyRefreshAdjust({
              dashboardId: id,
              data,
              ...adjustment,
              changed: saveType === SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
            }),
          );
          return undefined;
        }
        const {
          time_range_adjustments: adjustments,
          time_range_adjustments_fingerprint: fingerprint,
        } = parsed as ClientErrorObject & {
          time_range_adjustments?: TimeRangeAdjustment[];
          time_range_adjustments_fingerprint?: string;
        };
        if (!Array.isArray(adjustments) || typeof fingerprint !== 'string') {
          return onError(response);
        }
        dispatch(saveDashboardFinished());
        dispatch(
          setCopyAdjustConfirm({
            dashboardId: id,
            data,
            adjustments,
            fingerprint,
            changed: Boolean(timeRangeAdjustmentsFingerprint),
          }),
        );
        return undefined;
      });
  };
}

// ---------------------------------------------------------------------------
// Chart refresh
// ---------------------------------------------------------------------------

export function fetchCharts(
  chartList: number[] = [],
  force = false,
  interval = 0,
  dashboardId?: number,
  onSkipLoadingChart?: (chartId: number) => void,
): (dispatch: AppDispatch, getState: GetState) => Promise<void> {
  return (dispatch: AppDispatch, getState: GetState) => {
    const refresh = (chartKey: number): Promise<unknown> => {
      if (
        onSkipLoadingChart &&
        shouldAutoRefreshSkipChart(getState(), chartKey)
      ) {
        onSkipLoadingChart(chartKey);
        return Promise.resolve();
      }
      return Promise.resolve(
        dispatch(refreshChart(chartKey, force, dashboardId)),
      );
    };

    if (!interval) {
      return Promise.all(chartList.map(refresh)).then(() => undefined);
    }

    const { metadata } = getState().dashboardInfo;
    const meta = metadata as JsonObject;
    const refreshTime = Math.max(
      interval,
      (meta.stagger_time as number) || 5000,
    ); // default 5 seconds
    // Normalize stagger_refresh to boolean without mutating state
    let staggerRefresh: boolean;
    if (typeof meta.stagger_refresh === 'boolean') {
      staggerRefresh = meta.stagger_refresh;
    } else {
      staggerRefresh =
        meta.stagger_refresh === undefined
          ? true
          : meta.stagger_refresh === 'true';
    }
    // Only stagger when there are multiple charts to avoid division by zero
    const delay =
      staggerRefresh && chartList.length > 1
        ? refreshTime / (chartList.length - 1)
        : 0;
    return Promise.all(
      chartList.map(
        (chartKey: number, i: number) =>
          new Promise<void>((resolve, reject) => {
            setTimeout(() => {
              refresh(chartKey)
                .then(() => resolve())
                .catch(reject);
            }, delay * i);
          }),
      ),
    ).then(() => undefined);
  };
}

const refreshCharts = (
  chartList: number[],
  force: boolean,
  interval: number,
  dashboardId: number | undefined,
  dispatch: AppDispatch,
  onSkipLoadingChart?: (chartId: number) => void,
): Promise<void> =>
  dispatch(
    fetchCharts(chartList, force, interval, dashboardId, onSkipLoadingChart),
  );

export const ON_FILTERS_REFRESH = 'ON_FILTERS_REFRESH';

interface OnFiltersRefreshAction {
  type: typeof ON_FILTERS_REFRESH;
  force: boolean;
}

export function onFiltersRefresh(force = true): OnFiltersRefreshAction {
  return { type: ON_FILTERS_REFRESH, force };
}

export const ON_FILTERS_REFRESH_SUCCESS = 'ON_FILTERS_REFRESH_SUCCESS';

interface OnFiltersRefreshSuccessAction {
  type: typeof ON_FILTERS_REFRESH_SUCCESS;
}

export function onFiltersRefreshSuccess(): OnFiltersRefreshSuccessAction {
  return { type: ON_FILTERS_REFRESH_SUCCESS };
}

export const ON_REFRESH_SUCCESS = 'ON_REFRESH_SUCCESS';

interface OnRefreshSuccessAction {
  type: typeof ON_REFRESH_SUCCESS;
}

export function onRefreshSuccess(): OnRefreshSuccessAction {
  return { type: ON_REFRESH_SUCCESS };
}

export const ON_REFRESH = 'ON_REFRESH';

export function onRefresh(
  chartList: number[] = [],
  force = false,
  interval = 0,
  dashboardId?: number,
  skipFiltersRefresh = false,
  isLazyLoad = false,
  onSkipLoadingChart?: (chartId: number) => void,
): (dispatch: AppDispatch) => Promise<void> {
  return (dispatch: AppDispatch) => {
    // Only dispatch ON_REFRESH for dashboard-level refreshes
    // Skip it for lazy-loaded tabs to prevent infinite loops
    if (!isLazyLoad) {
      dispatch({ type: ON_REFRESH });
    }

    return refreshCharts(
      chartList,
      force,
      interval,
      dashboardId,
      dispatch,
      onSkipLoadingChart,
    ).then(() => {
      dispatch(onRefreshSuccess());
      if (!skipFiltersRefresh && !isLazyLoad) {
        dispatch(onFiltersRefresh(force));
      }
    });
  };
}

export const SHOW_BUILDER_PANE = 'SHOW_BUILDER_PANE';

interface ShowBuilderPaneAction {
  type: typeof SHOW_BUILDER_PANE;
}

export function showBuilderPane(): ShowBuilderPaneAction {
  return { type: SHOW_BUILDER_PANE };
}

// ---------------------------------------------------------------------------
// Slice management
// ---------------------------------------------------------------------------

export function addSliceToDashboard(
  id: number,
): (dispatch: AppDispatch, getState: GetState) => Promise<void> | AnyAction {
  return (dispatch: AppDispatch, getState: GetState) => {
    const { sliceEntities } = getState();
    const selectedSlice = sliceEntities.slices[id];
    if (!selectedSlice) {
      return dispatch(
        addWarningToast(
          'Sorry, there is no chart definition associated with the chart trying to be added.',
        ),
      );
    }
    const form_data = {
      ...selectedSlice.form_data,
      slice_id: selectedSlice.slice_id,
    } as JsonObject;
    const newChart = {
      ...initChart,
      id,
      form_data: applyDefaultFormData(
        form_data as Parameters<typeof applyDefaultFormData>[0],
      ),
    };

    return Promise.all([
      dispatch(addChart(newChart, id)),
      dispatch(
        fetchDatasourceMetadata(
          form_data.datasource as string,
          (form_data.datasource as string).endsWith(
            `__${DatasourceType.SemanticView}`,
          )
            ? getState().dashboardInfo.id
            : undefined,
        ),
      ),
    ]).then(() => {
      dispatch(addSlice(selectedSlice as Slice));
    });
  };
}

export function removeSliceFromDashboard(
  id: number,
): (dispatch: AppDispatch) => void {
  return (dispatch: AppDispatch) => {
    dispatch(removeSlice(id));
    dispatch(removeChart(id));
    getLabelsColorMap().removeSlice(id);
  };
}

export const SET_COLOR_SCHEME = 'SET_COLOR_SCHEME';

interface SetColorSchemeAction {
  type: typeof SET_COLOR_SCHEME;
  colorScheme: string;
}

export function setColorScheme(colorScheme: string): SetColorSchemeAction {
  return { type: SET_COLOR_SCHEME, colorScheme };
}

export const SET_DIRECT_PATH = 'SET_DIRECT_PATH';

interface SetDirectPathAction {
  type: typeof SET_DIRECT_PATH;
  path: string[];
}

export function setDirectPathToChild(path: string[]): SetDirectPathAction {
  return { type: SET_DIRECT_PATH, path };
}

// ---------------------------------------------------------------------------
// Tab management
// ---------------------------------------------------------------------------

export const SET_ACTIVE_TAB = 'SET_ACTIVE_TAB';

interface FindTabsToRestoreResult {
  activeTabs: string[];
  inactiveTabs: string[];
}

function findTabsToRestore(
  tabId: string,
  prevTabId: string | undefined,
  dashboardState: DashboardState,
  dashboardLayout: RootState['dashboardLayout'],
): FindTabsToRestoreResult {
  const { activeTabs: prevActiveTabs, inactiveTabs: prevInactiveTabs } =
    dashboardState;
  const { present: currentLayout } = dashboardLayout;
  const restoredTabs: string[] = [];
  const queue: string[] = [tabId];
  const visited = new Set<string>();
  while (queue.length > 0) {
    const seek = queue.shift()!;
    if (!visited.has(seek)) {
      visited.add(seek);
      const found =
        prevInactiveTabs?.filter(inactiveTabId =>
          (currentLayout[inactiveTabId]?.parents ?? [])
            .filter((parentId: string) => parentId.startsWith('TAB-'))
            .slice(-1)
            .includes(seek),
        ) ?? [];
      restoredTabs.push(...found);
      queue.push(...found);
    }
  }
  const activeTabs =
    restoredTabs.length > 0 ? [tabId].concat(restoredTabs) : [tabId];
  const tabChanged = Boolean(prevTabId) && tabId !== prevTabId;
  const inactiveTabs = tabChanged
    ? (prevActiveTabs || []).filter(
        (activeTabId: string) =>
          activeTabId !== prevTabId &&
          (currentLayout[activeTabId]?.parents ?? []).includes(prevTabId!),
      )
    : [];
  return {
    activeTabs,
    inactiveTabs,
  };
}

interface SetActiveTabAction {
  type: typeof SET_ACTIVE_TAB;
  activeTabs: string[];
  prevTabId: string | undefined;
  inactiveTabs: string[];
}

export function setActiveTab(
  tabId: string,
  prevTabId?: string,
): (dispatch: AppDispatch, getState: GetState) => SetActiveTabAction {
  return (dispatch: AppDispatch, getState: GetState) => {
    const { dashboardLayout, dashboardState } = getState();
    const { activeTabs, inactiveTabs } = findTabsToRestore(
      tabId,
      prevTabId,
      dashboardState,
      dashboardLayout,
    );

    return dispatch({
      type: SET_ACTIVE_TAB,
      activeTabs,
      prevTabId,
      inactiveTabs,
    } as SetActiveTabAction);
  };
}

// Even though SET_ACTIVE_TABS is not being called from Superset's codebase,
// it is being used by Preset extensions.
export const SET_ACTIVE_TABS = 'SET_ACTIVE_TABS';

interface SetActiveTabsAction {
  type: typeof SET_ACTIVE_TABS;
  activeTabs: string[];
}

export function setActiveTabs(activeTabs: string[]): SetActiveTabsAction {
  return { type: SET_ACTIVE_TABS, activeTabs };
}

// ---------------------------------------------------------------------------
// Filter focus
// ---------------------------------------------------------------------------

export const SET_FOCUSED_FILTER_FIELD = 'SET_FOCUSED_FILTER_FIELD';

interface SetFocusedFilterFieldAction {
  type: typeof SET_FOCUSED_FILTER_FIELD;
  chartId: number;
  column: string;
}

export function setFocusedFilterField(
  chartId: number,
  column: string,
): SetFocusedFilterFieldAction {
  return { type: SET_FOCUSED_FILTER_FIELD, chartId, column };
}

export const UNSET_FOCUSED_FILTER_FIELD = 'UNSET_FOCUSED_FILTER_FIELD';

interface UnsetFocusedFilterFieldAction {
  type: typeof UNSET_FOCUSED_FILTER_FIELD;
  chartId: number;
  column: string;
}

export function unsetFocusedFilterField(
  chartId: number,
  column: string,
): UnsetFocusedFilterFieldAction {
  return { type: UNSET_FOCUSED_FILTER_FIELD, chartId, column };
}

// ---------------------------------------------------------------------------
// Full-size chart
// ---------------------------------------------------------------------------

export const SET_FULL_SIZE_CHART_ID = 'SET_FULL_SIZE_CHART_ID';

interface SetFullSizeChartIdAction {
  type: typeof SET_FULL_SIZE_CHART_ID;
  chartId: number | null;
}

export function setFullSizeChartId(
  chartId: number | null,
): SetFullSizeChartIdAction {
  return { type: SET_FULL_SIZE_CHART_ID, chartId };
}

// ---------------------------------------------------------------------------
// Chart state (AG Grid persistence, etc.)
// ---------------------------------------------------------------------------

export const UPDATE_CHART_STATE = 'UPDATE_CHART_STATE';

interface UpdateChartStateAction {
  type: typeof UPDATE_CHART_STATE;
  chartId: number;
  vizType: string;
  chartState: AgGridChartState;
  lastModified: number;
}

export function updateChartState(
  chartId: number,
  vizType: string,
  chartState: AgGridChartState,
): UpdateChartStateAction {
  return {
    type: UPDATE_CHART_STATE,
    chartId,
    vizType,
    chartState,
    lastModified: Date.now(),
  };
}

export const REMOVE_CHART_STATE = 'REMOVE_CHART_STATE';

interface RemoveChartStateAction {
  type: typeof REMOVE_CHART_STATE;
  chartId: number;
}

export function removeChartState(chartId: number): RemoveChartStateAction {
  return { type: REMOVE_CHART_STATE, chartId };
}

export const RESTORE_CHART_STATES = 'RESTORE_CHART_STATES';

interface RestoreChartStatesAction {
  type: typeof RESTORE_CHART_STATES;
  chartStates: DashboardChartStates;
}

export function restoreChartStates(
  chartStates: DashboardChartStates,
): RestoreChartStatesAction {
  return { type: RESTORE_CHART_STATES, chartStates };
}

export const CLEAR_ALL_CHART_STATES = 'CLEAR_ALL_CHART_STATES';

interface ClearAllChartStatesAction {
  type: typeof CLEAR_ALL_CHART_STATES;
}

export function clearAllChartStates(): ClearAllChartStatesAction {
  return { type: CLEAR_ALL_CHART_STATES };
}

// ---------------------------------------------------------------------------
// Undo history
// ---------------------------------------------------------------------------

export const SET_MAX_UNDO_HISTORY_EXCEEDED = 'SET_MAX_UNDO_HISTORY_EXCEEDED';

interface SetMaxUndoHistoryExceededAction {
  type: typeof SET_MAX_UNDO_HISTORY_EXCEEDED;
  payload: { maxUndoHistoryExceeded: boolean };
}

export function setMaxUndoHistoryExceeded(
  maxUndoHistoryExceeded = true,
): SetMaxUndoHistoryExceededAction {
  return {
    type: SET_MAX_UNDO_HISTORY_EXCEEDED,
    payload: { maxUndoHistoryExceeded },
  };
}

export function maxUndoHistoryToast(): (
  dispatch: AppDispatch,
  getState: GetState,
) => AnyAction {
  return (dispatch: AppDispatch, getState: GetState) => {
    const { dashboardLayout } = getState();
    const historyLength = dashboardLayout.past.length;

    return dispatch(
      addWarningToast(
        t(
          'You have used all %(historyLength)s undo slots and will not be able to fully undo subsequent actions. You may save your current state to reset the history.',
          { historyLength },
        ),
      ),
    );
  };
}

// ---------------------------------------------------------------------------
// Datasets status
// ---------------------------------------------------------------------------

export const SET_DATASETS_STATUS = 'SET_DATASETS_STATUS';

interface SetDatasetsStatusAction {
  type: typeof SET_DATASETS_STATUS;
  status: ResourceStatus;
}

export function setDatasetsStatus(
  status: ResourceStatus,
): SetDatasetsStatusAction {
  return {
    type: SET_DATASETS_STATUS,
    status,
  };
}

// ---------------------------------------------------------------------------
// Color persistence
// ---------------------------------------------------------------------------

// A page can unload while a color write is pending. Scope requests and
// refusal notifications to the store that owns the dashboard.
const colorWrites = new WeakMap<
  AppDispatch,
  {
    id: number;
    liveRevision: number;
    pending: boolean;
    warned: boolean;
    retryOnExit?: boolean;
  }
>();

// The colors endpoint merges only submitted keys. Scheme and custom labels
// belong to an explicit dashboard save and may have changed in another tab.
const derivedColors = (metadata: JsonObject) => ({
  color_scheme_domain: metadata.color_scheme_domain || [],
  shared_label_colors: metadata.shared_label_colors || [],
  map_label_colors: metadata.map_label_colors || {},
});

/** Selection blocks writes during loading. Hydration keeps them blocked through exit. */
export const isDashboardColorSyncPaused = ({
  dashboardInfo,
  dashboardState,
  versionHistory,
}: RootState) =>
  Boolean(
    dashboardInfo?.restorePending ||
    dashboardState.versionPreview ||
    (versionHistory &&
      selectIsDashboardVersionPreviewActive({ versionHistory }) &&
      (!dashboardInfo?.uuid ||
        !versionHistory.preview?.entityUuid ||
        versionHistory.preview.entityUuid === dashboardInfo.uuid)),
  );

/** A timer, Retry or unload can run after a draft or preview has started. */
export const canSyncDashboardColors = (state: RootState) =>
  !isDashboardColorSyncPaused(state) &&
  !state.dashboardState.editMode &&
  !state.dashboardState.hasUnsavedChanges &&
  !state.dashboardState.dashboardIsSaving;

/** Sync the latest derived maps, with one request per dashboard in flight. */
export const persistDashboardLabelsColor =
  (retry = false) =>
  async (dispatch: AppDispatch, getState: GetState): Promise<void> => {
    const {
      dashboardInfo: { id, dash_edit_perm: canEdit, dashboardLoad },
      dashboardState,
    } = getState();
    if (
      !dashboardState.labelsColorMapMustSync &&
      !dashboardState.sharedLabelsColorsMustSync
    )
      return;
    const liveRevision = dashboardLoad?.liveRevision ?? 0;
    let write = colorWrites.get(dispatch);
    if (write?.id !== id || write.liveRevision !== liveRevision)
      write = undefined;
    if (isDashboardColorSyncPaused(getState())) {
      if (retry && write) write.retryOnExit = true;
      return;
    }
    if (canEdit) {
      if (!write) {
        write = { id, liveRevision, pending: false, warned: false };
        colorWrites.set(dispatch, write);
      }
      if (write.pending || (write.warned && !retry)) return;
      write.retryOnExit = false;
      const isCurrent = () => {
        const { dashboardInfo } = getState();
        return (
          dashboardInfo.id === id &&
          !dashboardInfo.restorePending &&
          (dashboardInfo.dashboardLoad?.liveRevision ?? 0) === liveRevision &&
          colorWrites.get(dispatch) === write
        );
      };
      write.pending = true;
      write.warned = false;
      try {
        // A map can change while its dirty flag stays true. Coalesce changes
        // during each successful PUT into a single follow-up.
        while (isCurrent()) {
          const state = getState();
          if (
            !canSyncDashboardColors(state) ||
            !state.dashboardInfo.dash_edit_perm
          )
            return;
          const colors = derivedColors(state.dashboardInfo.metadata);
          await SupersetClient.put({
            endpoint: `/api/v1/dashboard/${id}/colors?mark_updated=false`,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(colors),
          });
          const current = getState();
          if (
            !isCurrent() ||
            !canSyncDashboardColors(current) ||
            (!current.dashboardState.labelsColorMapMustSync &&
              !current.dashboardState.sharedLabelsColorsMustSync)
          )
            return;
          if (isEqual(colors, derivedColors(current.dashboardInfo.metadata)))
            break;
        }
        if (!isCurrent()) return;
      } catch (error) {
        const reason = await getSaveRefusalReason(error).catch(() => undefined);
        if (!isCurrent()) return;
        write.warned = true;
        dispatch(
          addWarningToast(
            t(
              'Dashboard label colors could not be saved. %s',
              reason || t('Unexpected error'),
            ),
            {
              action: {
                label: t('Retry'),
                onClick: () => {
                  if (isCurrent()) dispatch(persistDashboardLabelsColor(true));
                },
              },
            },
          ),
        );
        return;
      } finally {
        write.pending = false;
      }
    }
    dispatch(setDashboardLabelsColorMapSynced());
    dispatch(setDashboardSharedLabelsColorsSynced());
  };

/** Retry clicks dismiss their toast, even when a preview delays the write. */
export const resumeDeferredColorRetry =
  () => (dispatch: AppDispatch, getState: GetState) => {
    const write = colorWrites.get(dispatch);
    const { dashboardInfo } = getState();
    if (
      write?.retryOnExit &&
      write.id === dashboardInfo.id &&
      write.liveRevision === (dashboardInfo.dashboardLoad?.liveRevision ?? 0)
    ) {
      dispatch(persistDashboardLabelsColor(true));
    }
  };

/**
 * Checks the stored dashboard metadata for inconsistencies.
 * Update the current metadata with validated color information.
 * It runs only on Dashboard page load.
 *
 * @param metadata - the stored dashboard metadata
 * @returns void
 */
export const applyDashboardLabelsColorOnLoad =
  (metadata: JsonObject) =>
  async (dispatch: AppDispatch): Promise<void> => {
    try {
      const customLabelsColor = (metadata.label_colors || {}) as Record<
        string,
        string
      >;
      let hasChanged = false;

      // backward compatibility of shared_label_colors
      const sharedLabels = metadata.shared_label_colors || [];
      if (
        !Array.isArray(sharedLabels) &&
        Object.keys(sharedLabels as Record<string, unknown>).length > 0
      ) {
        hasChanged = true;
        dispatch(
          setDashboardMetadata({
            shared_label_colors: [],
          }),
        );
      }
      // backward compatibility of map_label_colors
      const hasMapLabelColors = !!metadata.map_label_colors;

      let updatedScheme = metadata.color_scheme as string | undefined;
      const categoricalSchemes = getCategoricalSchemeRegistry();
      const colorSchemeRegistry = categoricalSchemes.get(
        updatedScheme as string,
        true,
      );
      const hasInvalidColorScheme = !!updatedScheme && !colorSchemeRegistry;

      // color scheme might not exist any longer
      if (hasInvalidColorScheme) {
        const defaultScheme = categoricalSchemes.defaultKey;
        const fallbackScheme = defaultScheme?.toString() || 'supersetColors';
        hasChanged = true;
        updatedScheme = fallbackScheme;

        dispatch(setColorScheme(updatedScheme));
        dispatch(
          setDashboardMetadata({
            color_scheme: updatedScheme,
          }),
        );
      }

      // the stored color domain registry and fresh might differ at this point
      const freshColorSchemeDomain = updatedScheme
        ? getColorSchemeDomain(updatedScheme)
        : [];
      const currentColorSchemeDomain =
        (metadata.color_scheme_domain as string[]) || [];

      if (!isEqual(freshColorSchemeDomain, currentColorSchemeDomain)) {
        hasChanged = true;
        dispatch(
          setDashboardMetadata({
            color_scheme_domain: freshColorSchemeDomain,
          }),
        );
      }

      // if color scheme is invalid or map is missing, apply a fresh color map
      // if valid, apply the stored map to keep consistency across refreshes
      const shouldGoFresh = !hasMapLabelColors || hasInvalidColorScheme;
      applyColors(metadata, shouldGoFresh);

      if (shouldGoFresh) {
        hasChanged = true;
        dispatch(
          setDashboardMetadata({
            map_label_colors: getFreshLabelsColorMapEntries(customLabelsColor),
          }),
        );
      }

      if (hasChanged) {
        dispatch(setDashboardLabelsColorMapSync());
      }
    } catch (e) {
      logging.error('Failed to update dashboard color on load:', e);
    }
  };

/** A full-render decision belongs to one chart registry, even on a same-ID reload. */
function scheduleColorSync(getState: GetState, sync: () => void) {
  const state = getState();
  if (isDashboardColorSyncPaused(state)) return undefined;
  const { id, dashboardLoad } = state.dashboardInfo;
  const timer = setTimeout(() => {
    const current = getState();
    if (
      current.dashboardInfo.id === id &&
      current.dashboardInfo.dashboardLoad === dashboardLoad &&
      !isDashboardColorSyncPaused(current)
    )
      sync();
  }, 500);
  return () => clearTimeout(timer);
}

/**
 *
 * Ensure that the stored color map matches fresh map.
 *
 * @param metadata - the dashboard metadata
 * @param forceFresh - when true (all charts have rendered and no filter is
 * applied) the stored map is replaced by the fresh one, dropping labels no
 * chart renders anymore
 * @returns A cleanup function when a calculation was scheduled.
 */
export const ensureSyncedLabelsColorMap =
  (metadata: JsonObject, forceFresh = false) =>
  (dispatch: AppDispatch, getState: GetState) =>
    scheduleColorSync(getState, () => {
      const {
        dashboardInfo,
        dashboardState: { labelsColorMapMustSync },
      } = getState();
      // the metadata may have changed during the delay (e.g. a new color scheme)
      const currentMetadata: JsonObject = dashboardInfo?.metadata ?? metadata;
      const customLabelsColor = (currentMetadata.label_colors || {}) as Record<
        string,
        string
      >;
      const fullLabelsColors = getDynamicLabelsColors(
        (currentMetadata.map_label_colors || {}) as Record<string, string>,
        customLabelsColor,
      );
      const freshColorMapEntries =
        getFreshLabelsColorMapEntries(customLabelsColor);
      const hasStaleLabels =
        forceFresh &&
        Object.keys(fullLabelsColors).some(
          label => !Object.hasOwn(freshColorMapEntries, label),
        );
      const isMapSynced =
        !hasStaleLabels &&
        isLabelsColorMapSynced(
          fullLabelsColors,
          freshColorMapEntries,
          customLabelsColor,
        );

      if (!isMapSynced) {
        dispatch(
          setDashboardMetadata({
            map_label_colors: forceFresh
              ? freshColorMapEntries
              : // keep stored labels of charts that have not rendered yet (e.g. other tabs)
                { ...fullLabelsColors, ...freshColorMapEntries },
          }),
        );
      }

      if (!isMapSynced && !labelsColorMapMustSync) {
        // prepare to persist the just applied labels color map
        dispatch(setDashboardLabelsColorMapSync());
      }
    });

/**
 *
 * Ensure that the stored shared labels colors match current.
 *
 * @param metadata - the dashboard metadata
 * @param forceFresh - when true it will use the fresh shared labels ignoring stored ones
 * @returns A cleanup function when a calculation was scheduled.
 */
export const ensureSyncedSharedLabelsColors =
  (metadata: JsonObject, forceFresh = false) =>
  (dispatch: AppDispatch, getState: GetState) =>
    scheduleColorSync(getState, () => {
      const {
        dashboardInfo,
        dashboardState: { sharedLabelsColorsMustSync },
      } = getState();
      const sharedLabelsColors = enforceSharedLabelsColorsArray(
        (dashboardInfo.metadata ?? metadata).shared_label_colors,
      );
      const freshLabelsColors = getFreshSharedLabels(
        forceFresh ? [] : sharedLabelsColors,
      );
      const isSharedLabelsColorsSynced = isEqual(
        [...sharedLabelsColors].sort(),
        freshLabelsColors.sort(),
      );
      const mustSync = !isSharedLabelsColorsSynced;

      if (mustSync) {
        dispatch(
          setDashboardMetadata({
            shared_label_colors: freshLabelsColors,
          }),
        );
      }

      if (mustSync && !sharedLabelsColorsMustSync) {
        // prepare to persist the shared labels colors
        dispatch(setDashboardSharedLabelsColorsSync());
      }
    });

/**
 *
 * Updates the color map with new labels and colors as they appear.
 *
 * @param renderedChartIds - the charts that have finished rendering
 * @returns void
 */
export const updateDashboardLabelsColor =
  (renderedChartIds: number[]) =>
  (_: AppDispatch, getState: GetState): void => {
    try {
      const {
        dashboardInfo: { metadata },
        charts,
      } = getState();
      const colorScheme = metadata.color_scheme as string | undefined;
      const labelsColorMapInstance = getLabelsColorMap();
      const sharedLabelsColors = enforceSharedLabelsColorsArray(
        metadata.shared_label_colors,
      );
      const customLabelsColors = (metadata.label_colors || {}) as Record<
        string,
        string
      >;
      const fullLabelsColors = getDynamicLabelsColors(
        (metadata.map_label_colors || {}) as Record<string, string>,
        customLabelsColors,
      );

      // for dashboards with no color scheme, the charts should always use their individual schemes
      // this logic looks for unique labels (not shared across multiple charts) of each rendered chart
      // it applies a new color to those unique labels when the applied scheme is not up to date
      // while leaving shared label colors and custom label colors intact for color consistency
      const shouldReset: string[] = [];
      if (renderedChartIds.length > 0) {
        const sharedLabelsSet = new Set(sharedLabelsColors);
        renderedChartIds.forEach((chartId: number) => {
          const chartObj = charts[chartId];
          const formData =
            (chartObj?.form_data as JsonObject) ||
            (chartObj?.latestQueryFormData as JsonObject);
          // ensure charts have their original color scheme always available
          labelsColorMapInstance.setOwnColorScheme(
            formData.slice_id as number,
            formData.color_scheme as string,
          );

          // if dashboard has a scheme, charts should ignore individual schemes
          // thus following logic is inapplicable if a dashboard color scheme exists
          if (colorScheme) return;

          const chartColorScheme = formData.color_scheme as string;
          const currentChartConfig = labelsColorMapInstance.chartsLabelsMap.get(
            formData.slice_id as number,
          );
          const currentChartLabels =
            ((currentChartConfig as JsonObject)?.labels as string[]) || [];
          const uniqueChartLabels = currentChartLabels.filter(
            (l: string) =>
              !sharedLabelsSet.has(l) &&
              !Object.prototype.hasOwnProperty.call(customLabelsColors, l),
          );

          // Map unique labels to colors
          const uniqueChartLabelsColor = new Set(
            uniqueChartLabels
              .map((l: string) => fullLabelsColors[l])
              .filter(Boolean),
          );

          const expectedColorsForChartScheme = new Set(
            getColorSchemeDomain(chartColorScheme),
          );

          // Check if any unique label color is not in the expected colors set
          const shouldResetColors = [...uniqueChartLabelsColor].some(
            (color: string) => !expectedColorsForChartScheme.has(color),
          );

          // Only push uniqueChartLabels if they require resetting
          if (shouldResetColors) shouldReset.push(...uniqueChartLabels);
        });
      }

      // an existing map is available, use merge option
      // to only apply colors to newly found labels
      const shouldGoFresh = shouldReset.length > 0 ? shouldReset : false;
      const shouldMerge = !shouldGoFresh;
      // re-apply the color map first to get fresh maps accordingly
      applyColors(metadata, shouldGoFresh, shouldMerge);
    } catch (e) {
      logging.error('Failed to update colors for new charts and labels:', e);
    }
  };
