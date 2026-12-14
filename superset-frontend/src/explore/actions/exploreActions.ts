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
import rison from 'rison';
import { clearDataMask } from 'src/dataMask/actions';
import { Dataset } from '@superset-ui/chart-controls';
import { t } from '@apache-superset/core/translation';
import { SupersetClient, QueryFormData } from '@superset-ui/core';
import { Dispatch } from 'redux';
import {
  addDangerToast,
  toastActions,
} from 'src/components/MessageToasts/actions';
import { Slice } from 'src/types/Chart';
import {
  CompatibilityResult,
  ExplorePageState,
  SaveActionType,
} from 'src/explore/types';

export const RESET_SEMANTIC_SELECTIONS = 'RESET_SEMANTIC_SELECTIONS';
export function resetSemanticSelections(sliceId?: number) {
  return (dispatch: Dispatch) => {
    if (sliceId !== undefined) dispatch(clearDataMask(sliceId));
    dispatch({ type: RESET_SEMANTIC_SELECTIONS });
  };
}

export const UPDATE_FORM_DATA_BY_DATASOURCE = 'UPDATE_FORM_DATA_BY_DATASOURCE';
export function updateFormDataByDatasource(
  prevDatasource: Dataset,
  newDatasource: Dataset,
) {
  return {
    type: UPDATE_FORM_DATA_BY_DATASOURCE,
    prevDatasource,
    newDatasource,
  };
}

export const POST_DATASOURCE_STARTED = 'POST_DATASOURCE_STARTED';
export const FETCH_DATASOURCE_SUCCEEDED = 'FETCH_DATASOURCE_SUCCEEDED';
export function fetchDatasourceSucceeded() {
  return { type: FETCH_DATASOURCE_SUCCEEDED };
}

export const FETCH_DATASOURCES_STARTED = 'FETCH_DATASOURCES_STARTED';
export function fetchDatasourcesStarted() {
  return { type: FETCH_DATASOURCES_STARTED };
}

export const FETCH_DATASOURCES_SUCCEEDED = 'FETCH_DATASOURCES_SUCCEEDED';
export function fetchDatasourcesSucceeded() {
  return { type: FETCH_DATASOURCES_SUCCEEDED };
}

export const TOGGLE_FAVE_STAR = 'TOGGLE_FAVE_STAR';
export function toggleFaveStar(isStarred: boolean) {
  return { type: TOGGLE_FAVE_STAR, isStarred };
}

export const FETCH_FAVE_STAR = 'FETCH_FAVE_STAR';
export function fetchFaveStar(sliceId: string) {
  return function (dispatch: Dispatch) {
    SupersetClient.get({
      endpoint: `/api/v1/chart/favorite_status/?q=${rison.encode([sliceId])}`,
    }).then(({ json }) => {
      dispatch(toggleFaveStar(!!json?.result?.[0]?.value));
    });
  };
}

export const SAVE_FAVE_STAR = 'SAVE_FAVE_STAR';
export function saveFaveStar(sliceId: string, isStarred: boolean) {
  return function (dispatch: Dispatch) {
    const endpoint = `/api/v1/chart/${sliceId}/favorites/`;
    const apiCall = isStarred
      ? SupersetClient.delete({
          endpoint,
        })
      : SupersetClient.post({ endpoint });

    apiCall
      .then(() => dispatch(toggleFaveStar(!isStarred)))
      .catch(() => {
        dispatch(
          addDangerToast(t('An error occurred while starring this chart')),
        );
      });
  };
}

export const SET_FIELD_VALUE = 'SET_FIELD_VALUE';
export function setControlValue(
  controlName: string,
  value: any,
  validationErrors?: any[],
  options?: {
    /**
     * Marks a dispatch that no user gesture produced — effects rewriting
     * transferred controls, derived values set alongside another control,
     * and similar. The version-history session log skips these so an
     * untouched chart never reports unsaved changes the user didn't make.
     */
    programmatic?: boolean;
  },
) {
  return {
    type: SET_FIELD_VALUE,
    controlName,
    value,
    validationErrors,
    programmatic: options?.programmatic ?? false,
  };
}

export const SET_EXPLORE_CONTROLS = 'UPDATE_EXPLORE_CONTROLS';
export function setExploreControls(formData: QueryFormData) {
  return { type: SET_EXPLORE_CONTROLS, formData };
}

export const SET_FORM_DATA = 'UPDATE_FORM_DATA';
export function setFormData(formData: QueryFormData) {
  return { type: SET_FORM_DATA, formData };
}

export const UPDATE_CHART_TITLE = 'UPDATE_CHART_TITLE';
export function updateChartTitle(sliceName: string) {
  return { type: UPDATE_CHART_TITLE, sliceName };
}

export const SET_SAVE_ACTION = 'SET_SAVE_ACTION';
export function setSaveAction(saveAction: SaveActionType | null) {
  return { type: SET_SAVE_ACTION, saveAction };
}

export const CREATE_NEW_SLICE = 'CREATE_NEW_SLICE';
export function createNewSlice(
  can_add: boolean,
  can_download: boolean,
  can_overwrite: boolean,
  slice: Slice,
  form_data: QueryFormData,
) {
  return {
    type: CREATE_NEW_SLICE,
    can_add,
    can_download,
    can_overwrite,
    slice,
    form_data,
  };
}

export const SLICE_UPDATED = 'SLICE_UPDATED';
export function sliceUpdated(slice: Slice) {
  return { type: SLICE_UPDATED, slice };
}

export const SET_FORCE_QUERY = 'SET_FORCE_QUERY';
export function setForceQuery(force: boolean) {
  return {
    type: SET_FORCE_QUERY,
    force,
  };
}

export const UPDATE_EXPLORE_CHART_STATE = 'UPDATE_EXPLORE_CHART_STATE';
export function updateExploreChartState(
  chartId: number,
  chartState: Record<string, unknown>,
) {
  return {
    type: UPDATE_EXPLORE_CHART_STATE,
    chartId,
    chartState,
    lastModified: Date.now(),
  };
}

export const SET_COMPATIBILITY = 'SET_COMPATIBILITY';
export function setCompatibility(compatibility: CompatibilityResult) {
  return { type: SET_COMPATIBILITY, compatibility };
}

// setTimeout delays are limited to a signed 32-bit integer in milliseconds.
const MAX_TIMEOUT_DELAY_MS = 2_147_483_647;

let compatibilityRequestSeq = 0;
let compatibilityExpiry: ReturnType<typeof setTimeout> | undefined;

/** Cancel both pending authority and replies when Explore leaves this selection. */
export function resetCompatibility() {
  compatibilityRequestSeq += 1;
  clearTimeout(compatibilityExpiry);
  compatibilityExpiry = undefined;
  return setCompatibility({ status: 'idle' });
}

/**
 * Fetch compatible metrics and dimensions for the current selection.
 *
 * Only fires for semantic views — SQL datasets always have full compatibility
 * so we short-circuit to `null` (no filtering) for everything else.
 *
 * Covers both real-time selection changes (M3) and saved-chart loading (M4):
 * call this thunk on mount as well as whenever the metric / dimension
 * selection changes in Explore.
 */
export function fetchCompatibility(
  datasourceType: string,
  datasourceId: number,
  selectedMetrics: string[],
  selectedDimensions: string[],
) {
  return async (
    dispatch: Dispatch,
    getState?: () => {
      explore: Pick<ExplorePageState['explore'], 'compatibility'>;
    },
  ) => {
    resetCompatibility();
    const requestSeq = compatibilityRequestSeq;

    if (datasourceType !== 'semantic_view') {
      if (getState?.().explore.compatibility?.status !== 'idle') {
        dispatch(setCompatibility({ status: 'idle' }));
      }
      return;
    }

    dispatch(setCompatibility({ status: 'loading' }));
    const startedAt = performance.now();

    try {
      const { json } = await SupersetClient.post({
        endpoint: `/api/v1/datasource/${datasourceType}/${datasourceId}/compatible`,
        jsonPayload: {
          selected_metrics: selectedMetrics,
          selected_dimensions: selectedDimensions,
          // Leave grains unpinned so the response can offer alternative buckets.
          // Execution validates the selected grain; these picker suggestions
          // intentionally describe the member combination, not a fixed bucket.
        },
      });
      if (requestSeq !== compatibilityRequestSeq) {
        return;
      }
      const evidence = json.result.compatibility_evidence;
      let remaining: number | undefined;
      if (
        Object.prototype.hasOwnProperty.call(
          json.result,
          'compatibility_evidence',
        )
      ) {
        remaining =
          evidence?.format_version === 1 &&
          ['known', 'partial'].includes(evidence.quality) &&
          typeof evidence.metadata_generation === 'string' &&
          evidence.metadata_generation.length > 0 &&
          Number.isFinite(evidence.valid_for_ms) &&
          evidence.valid_for_ms > 0
            ? Math.min(
                evidence.valid_for_ms - (performance.now() - startedAt),
                MAX_TIMEOUT_DELAY_MS,
              )
            : 0;
        if (remaining <= 0) {
          dispatch(
            setCompatibility({
              status: 'unknown',
              dimensionSupport: json.result.dimension_support,
            }),
          );
          return;
        }
      }
      dispatch(
        setCompatibility({
          status: 'verified',
          metrics: json.result.compatible_metrics ?? [],
          dimensions: json.result.compatible_dimensions ?? [],
          dimensionSupport: json.result.dimension_support,
          ...(remaining === undefined
            ? {}
            : { expiresAt: performance.now() + remaining }),
        }),
      );
      if (remaining !== undefined) {
        compatibilityExpiry = setTimeout(() => {
          if (requestSeq === compatibilityRequestSeq) {
            dispatch(
              setCompatibility({
                status: 'unknown',
                dimensionSupport: json.result.dimension_support,
              }),
            );
          }
        }, remaining);
      }
    } catch {
      // A failed request must stay distinguishable from loading and from a
      // valid empty result; consumers fall back to no filtering so the user
      // is never blocked.
      if (requestSeq !== compatibilityRequestSeq) {
        return;
      }
      dispatch(setCompatibility({ status: 'failed' }));
    }
  };
}

export const SET_STASH_FORM_DATA = 'SET_STASH_FORM_DATA';
export function setStashFormData(
  isHidden: boolean,
  fieldNames: ReadonlyArray<string>,
) {
  return {
    type: SET_STASH_FORM_DATA,
    isHidden,
    fieldNames,
  };
}

export const START_METADATA_LOADING = 'START_METADATA_LOADING';
export function startMetaDataLoading() {
  return { type: START_METADATA_LOADING };
}

export const STOP_METADATA_LOADING = 'STOP_METADATA_LOADING';
export function stopMetaDataLoading() {
  return { type: STOP_METADATA_LOADING };
}

export const SYNC_DATASOURCE_METADATA = 'SYNC_DATASOURCE_METADATA';
export function syncDatasourceMetadata(datasource: Dataset) {
  return { type: SYNC_DATASOURCE_METADATA, datasource };
}

export const exploreActions = {
  resetSemanticSelections,
  ...toastActions,
  fetchDatasourcesStarted,
  fetchDatasourcesSucceeded,
  toggleFaveStar,
  fetchFaveStar,
  saveFaveStar,
  setControlValue,
  setExploreControls,
  setStashFormData,
  updateChartTitle,
  createNewSlice,
  sliceUpdated,
  setForceQuery,
  syncDatasourceMetadata,
  fetchCompatibility,
  resetCompatibility,
};

export type ExploreActions = typeof exploreActions;
