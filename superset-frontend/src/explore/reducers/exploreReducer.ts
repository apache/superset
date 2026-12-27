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
import {
  ensureIsArray,
  getMetricLabel,
  QueryFormData,
  JsonValue,
  JsonObject,
  QueryFormMetric,
  VizType,
} from '@superset-ui/core';
import {
  ControlState,
  ControlStateMapping,
  Dataset,
  getSortControlsToClear,
  semanticGrainProps,
} from '@superset-ui/chart-controls';
import { isEqual, omit, pick } from 'lodash-es';
import { DYNAMIC_PLUGIN_CONTROLS_READY } from 'src/components/Chart/chartAction';
import { getControlsState } from 'src/explore/store';
import {
  getControlConfig,
  getControlStateFromControlConfig,
  getControlValuesCompatibleWithDatasource,
  StandardizedFormData,
} from 'src/explore/controlUtils';
import * as actions from 'src/explore/actions/exploreActions';
import { HYDRATE_EXPLORE, HydrateExplore } from '../actions/hydrateExplore';
import {
  ExploreTimeRangeCheck,
  ExploreTimeRangeLimits,
  SET_EXPLORE_TIME_RANGE_LIMITS,
  SET_TIME_RANGE_CHECK,
  SET_TIME_RANGE_RUN_ON_VALID,
  REQUEST_TIME_RANGE_FOCUS,
  TimeRangeFocusRequest,
  TimeRangeLimitsAction,
  TimeRangeRunOnValid,
} from '../actions/timeRangeLimitsActions';
import { Slice } from 'src/types/Chart';
import { CompatibilityResult, SaveActionType } from 'src/explore/types';

// Type definitions for explore state
export interface ExploreState {
  can_add?: boolean;
  can_download?: boolean;
  can_export_image?: boolean;
  can_copy_clipboard?: boolean;
  can_overwrite?: boolean;
  isDatasourceMetaLoading?: boolean;
  isDatasourcesLoading?: boolean;
  isStarred?: boolean;
  triggerRender?: boolean;
  datasource?: Dataset;
  controls: ControlStateMapping;
  form_data: QueryFormData;
  hiddenFormData?: Partial<QueryFormData>;
  slice?: Slice | null;
  sliceName?: string;
  controlsTransferred?: string[];
  standalone?: number | null;
  force?: boolean;
  common?: {
    conf: {
      DEFAULT_VIZ_TYPE?: string;
    };
  };
  metadata?: {
    editors?: string[] | null;
  };
  compatibility?: CompatibilityResult;
  saveAction?: SaveActionType | null;
  chartStates?: Record<number, JsonObject>;
  timeRangeLimits?: ExploreTimeRangeLimits;
  timeRangeCheck?: ExploreTimeRangeCheck;
  timeRangeRunOnValid?: TimeRangeRunOnValid | null;
  timeRangeFocusRequest?: TimeRangeFocusRequest | null;
}

// Action type definitions
interface DynamicPluginControlsReadyAction {
  type: typeof DYNAMIC_PLUGIN_CONTROLS_READY;
  controlsState: ControlStateMapping;
}

interface ToggleFaveStarAction {
  type: typeof actions.TOGGLE_FAVE_STAR;
  isStarred: boolean;
}

interface PostDatasourceStartedAction {
  type: typeof actions.POST_DATASOURCE_STARTED;
}

interface StartMetadataLoadingAction {
  type: typeof actions.START_METADATA_LOADING;
}

interface StopMetadataLoadingAction {
  type: typeof actions.STOP_METADATA_LOADING;
}

interface SyncDatasourceMetadataAction {
  type: typeof actions.SYNC_DATASOURCE_METADATA;
  datasource: Dataset;
}

interface UpdateFormDataByDatasourceAction {
  type: typeof actions.UPDATE_FORM_DATA_BY_DATASOURCE;
  prevDatasource: Dataset;
  newDatasource: Dataset & { uid: string };
}

interface FetchDatasourcesStartedAction {
  type: typeof actions.FETCH_DATASOURCES_STARTED;
}

interface SetFieldValueAction {
  type: typeof actions.SET_FIELD_VALUE;
  controlName: string;
  value: unknown;
  validationErrors?: string[];
}

interface SetExploreControlsAction {
  type: typeof actions.SET_EXPLORE_CONTROLS;
  formData: QueryFormData;
}

interface SetFormDataAction {
  type: typeof actions.SET_FORM_DATA;
  formData: QueryFormData;
}

interface UpdateChartTitleAction {
  type: typeof actions.UPDATE_CHART_TITLE;
  sliceName: string;
}

interface SetSaveActionAction {
  type: typeof actions.SET_SAVE_ACTION;
  saveAction: SaveActionType | null;
}

interface CreateNewSliceAction {
  type: typeof actions.CREATE_NEW_SLICE;
  slice: Slice;
  form_data: QueryFormData;
  can_add: boolean;
  can_download: boolean;
  can_overwrite: boolean;
}

interface SetStashFormDataAction {
  type: typeof actions.SET_STASH_FORM_DATA;
  fieldNames: readonly string[];
  isHidden: boolean;
}

// Editors arrive as subject IDs, select options, or API subject responses.
type EditorItem =
  | number
  | { value: number; label: string }
  | { id: number; label: string };

interface SliceUpdatedAction {
  type: typeof actions.SLICE_UPDATED;
  slice: Omit<Slice, 'editors'> & {
    editors?: EditorItem[];
    slice_name?: string;
  };
}

interface SetForceQueryAction {
  type: typeof actions.SET_FORCE_QUERY;
  force: boolean;
}

interface UpdateExploreChartStateAction {
  type: typeof actions.UPDATE_EXPLORE_CHART_STATE;
  chartId: number;
  chartState: Record<string, unknown>;
  lastModified: number;
}

interface SetCompatibilityAction {
  type: typeof actions.SET_COMPATIBILITY;
  compatibility: CompatibilityResult;
}

type ExploreAction =
  | DynamicPluginControlsReadyAction
  | ToggleFaveStarAction
  | PostDatasourceStartedAction
  | StartMetadataLoadingAction
  | StopMetadataLoadingAction
  | SyncDatasourceMetadataAction
  | UpdateFormDataByDatasourceAction
  | FetchDatasourcesStartedAction
  | SetFieldValueAction
  | SetExploreControlsAction
  | SetFormDataAction
  | UpdateChartTitleAction
  | SetSaveActionAction
  | CreateNewSliceAction
  | SetStashFormDataAction
  | SliceUpdatedAction
  | SetForceQueryAction
  | UpdateExploreChartStateAction
  | SetCompatibilityAction
  | TimeRangeLimitsAction
  | HydrateExplore
  | { type: typeof actions.RESET_SEMANTIC_SELECTIONS };

// Extended control state for dynamic form controls - uses Record for flexibility
// since control configs vary significantly across different control types
interface ExtendedControlState {
  [key: string]: unknown;
  value?: unknown;
  valueKey?: string;
  savedMetrics?: unknown[];
  columns?: unknown[];
  options?: unknown[];
  default?: unknown;
  rerender?: string[];
  renderTrigger?: boolean;
  validationErrors?: string[];
  validationDependencies?: string[];
}

interface MetricItem {
  label?: string;
}

const withoutAll = (list: unknown[] | undefined, removed: string[]) =>
  (list ?? []).filter(item => !removed.includes(item as string));

/**
 * Replace the errors the last check put on each control with the new check's,
 * in `externalValidationErrors` and in `validationErrors` (validators +
 * external, as `getControlState`).
 */
function applyTimeRangeCheckErrors(
  controls: ControlStateMapping,
  previous: Record<string, string[]>,
  next: Record<string, string[]>,
): ControlStateMapping {
  const names = new Set([...Object.keys(previous), ...Object.keys(next)]);
  if (!names.size) {
    return controls;
  }
  const updated = { ...controls };
  names.forEach(name => {
    const control = controls[name];
    if (!control) {
      return;
    }
    const removed = previous[name] ?? [];
    const added = next[name] ?? [];
    const external = [
      ...withoutAll(control.externalValidationErrors, removed),
      ...added,
    ];
    const validation = withoutAll(control.validationErrors, removed);
    added.forEach(message => {
      if (!validation.includes(message)) {
        validation.push(message);
      }
    });
    updated[name] = {
      ...control,
      externalValidationErrors: external,
      validationErrors: validation,
    };
  });
  return updated;
}

type ActionHandlers = {
  [key: string]: () => Partial<ExploreState> | ExploreState;
};

export default function exploreReducer(
  state: ExploreState = { controls: {}, form_data: {} as QueryFormData },
  action: ExploreAction,
): ExploreState {
  const actionHandlers: ActionHandlers = {
    [actions.RESET_SEMANTIC_SELECTIONS]() {
      const version = state.datasource?.semantic_selection_version;
      if (!version) return state;
      // Build from an allowlist: an old title can exactly match a current ID.
      const formData: QueryFormData = {
        datasource: state.form_data.datasource,
        viz_type: state.form_data.viz_type,
        slice_id: state.form_data.slice_id,
        semantic_selection_version: version,
      };
      const resetState: ExploreState = {
        ...state,
        controls: {},
        form_data: formData,
        hiddenFormData: {},
        controlsTransferred: [],
      };
      return {
        ...resetState,
        controls: getControlsState(
          resetState as Parameters<typeof getControlsState>[0],
          formData,
        ) as ControlStateMapping,
      };
    },
    [DYNAMIC_PLUGIN_CONTROLS_READY]() {
      const typedAction = action as DynamicPluginControlsReadyAction;
      return {
        ...state,
        controls: typedAction.controlsState,
      };
    },
    [actions.TOGGLE_FAVE_STAR]() {
      const typedAction = action as ToggleFaveStarAction;
      return {
        ...state,
        isStarred: typedAction.isStarred,
      };
    },
    [actions.POST_DATASOURCE_STARTED]() {
      return {
        ...state,
        isDatasourceMetaLoading: true,
      };
    },
    [actions.START_METADATA_LOADING]() {
      return {
        ...state,
        isDatasourceMetaLoading: true,
      };
    },
    [actions.STOP_METADATA_LOADING]() {
      return {
        ...state,
        isDatasourceMetaLoading: false,
      };
    },
    [actions.SYNC_DATASOURCE_METADATA]() {
      const typedAction = action as SyncDatasourceMetadataAction;
      return {
        ...state,
        datasource: typedAction.datasource,
      };
    },
    [actions.UPDATE_FORM_DATA_BY_DATASOURCE]() {
      const typedAction = action as UpdateFormDataByDatasourceAction;
      const newFormData = { ...state.form_data } as QueryFormData & {
        [key: string]: unknown;
      };
      const { prevDatasource, newDatasource } = typedAction;
      const controls = { ...state.controls } as Record<
        string,
        ExtendedControlState
      >;
      const controlsTransferred: string[] = [];

      if (
        prevDatasource.id !== newDatasource.id ||
        prevDatasource.type !== newDatasource.type
      ) {
        newFormData.datasource = newDatasource.uid;
        delete newFormData.semantic_selection_version;
      }
      // reset control values for column/metric related controls
      Object.entries(controls).forEach(([controlName, controlState]) => {
        if (
          // for direct column select controls
          controlState.valueKey === 'column_name' ||
          // for all other controls
          'savedMetrics' in controlState ||
          'columns' in controlState ||
          ('options' in controlState && !Array.isArray(controlState.options))
        ) {
          newFormData[controlName] = getControlValuesCompatibleWithDatasource(
            newDatasource,
            controlState as unknown as ControlState,
            controlState.value as JsonValue,
          );
          if (
            ensureIsArray(newFormData[controlName]).length > 0 &&
            newFormData[controlName] !== controls[controlName].default
          ) {
            controlsTransferred.push(controlName);
          }
        }
      });

      const newState: ExploreState = {
        ...state,
        controls: controls as ControlStateMapping,
        datasource: newDatasource,
        compatibility: { status: 'idle' },
      };
      return {
        ...newState,
        form_data: newFormData as QueryFormData,
        controls: getControlsState(
          newState as Parameters<typeof getControlsState>[0],
          newFormData as QueryFormData,
        ) as ControlStateMapping,
        controlsTransferred,
      };
    },
    [actions.FETCH_DATASOURCES_STARTED]() {
      return {
        ...state,
        isDatasourcesLoading: true,
      };
    },
    [actions.SET_FIELD_VALUE]() {
      const typedAction = action as SetFieldValueAction;
      const { controlName, value, validationErrors } = typedAction;
      let new_form_data: QueryFormData & { [key: string]: unknown } = {
        ...state.form_data,
        [controlName]: value,
      };
      const old_metrics_data = (state.form_data as { metrics?: MetricItem[] })
        .metrics;
      const new_column_config = (
        state.form_data as { column_config?: Record<string, unknown> }
      ).column_config
        ? {
            ...(state.form_data as { column_config?: Record<string, unknown> })
              .column_config,
          }
        : undefined;

      const vizType = new_form_data.viz_type;

      // if the controlName is metrics, and the metric column name is updated,
      // need to update column config as well to keep the previous config.
      if (controlName === 'metrics' && old_metrics_data && new_column_config) {
        (value as MetricItem[]).forEach((item, index) => {
          const itemExist = old_metrics_data.some(
            oldItem => oldItem?.label === item?.label,
          );

          if (
            !itemExist &&
            item?.label !== old_metrics_data[index]?.label &&
            old_metrics_data[index]?.label &&
            new_column_config[old_metrics_data[index].label!]
          ) {
            new_column_config[item.label!] =
              new_column_config[old_metrics_data[index].label!];

            delete new_column_config[old_metrics_data[index].label!];
          }
        });
        new_form_data.column_config = new_column_config;
      }

      // Use the processed control config (with overrides and everything)
      // if `controlName` does not exist in current controls,
      const controlConfig =
        state.controls[controlName] ||
        getControlConfig(controlName, vizType) ||
        null;

      // will call validators again
      const control: ExtendedControlState = {
        ...getControlStateFromControlConfig(
          controlConfig as Parameters<
            typeof getControlStateFromControlConfig
          >[0],
          state as Parameters<typeof getControlStateFromControlConfig>[1],
          value as JsonValue,
        ),
      } as ExtendedControlState;

      const column_config = {
        ...state.controls.column_config,
        ...(new_column_config && { value: new_column_config }),
      };

      const newState = {
        ...state,
        controls: {
          ...state.controls,
          ...(controlConfig && { [controlName]: control }),
          ...(controlName === 'metrics' && { column_config }),
        },
      };

      const rerenderedControls: Record<string, ExtendedControlState> = {};
      if (Array.isArray(control.rerender)) {
        control.rerender.forEach((rerenderControlName: string) => {
          const rerenderControl = (
            newState.controls as Record<string, ControlState>
          )[rerenderControlName];
          const updatedControl = getControlStateFromControlConfig(
            rerenderControl as Parameters<
              typeof getControlStateFromControlConfig
            >[0],
            newState as Parameters<typeof getControlStateFromControlConfig>[1],
            rerenderControl?.value,
          );
          rerenderedControls[rerenderControlName] = {
            ...updatedControl,
          } as ExtendedControlState;
          if (
            updatedControl &&
            !isEqual(updatedControl.value, rerenderControl?.value)
          ) {
            new_form_data[rerenderControlName] = updatedControl.value;
          }
        });
      }

      // combine newly detected errors with errors from `onChange` event of
      // each control component (passed via reducer action).
      const errors: string[] = control.validationErrors || [];
      (validationErrors || []).forEach(err => {
        // skip duplicated errors
        if (!errors.includes(err)) {
          errors.push(err);
        }
      });
      const hasErrors = errors && errors.length > 0;

      const isVizSwitch =
        controlName === 'viz_type' && value !== state.controls.viz_type?.value;
      let currentControlsState = state.controls;
      if (isVizSwitch) {
        // get StandardizedFormData from source form_data
        const sfd = new StandardizedFormData(state.form_data);
        const transformed = sfd.transform(value as string, {
          ...state,
          compatibility: { status: 'idle' },
        });
        new_form_data = transformed.formData;
        currentControlsState = transformed.controlsState;
      }

      const controlsTyped = state.controls as Record<
        string,
        ExtendedControlState
      >;

      // On a semantic view, Sort by may name only a metric on the chart. When
      // this change removes the sorted metric, clear the sort visibly rather
      // than leave a value the provider will refuse.
      const clearedSortControls = getSortControlsToClear({
        datasource: state.datasource,
        controls: controlsTyped,
        changedControl: controlName,
        previousFormData: state.form_data,
        nextFormData: new_form_data,
      });
      const clearedSortValues = Object.fromEntries(
        clearedSortControls.map(name => [name, null]),
      );
      Object.assign(new_form_data, clearedSortValues);

      // Clearing a Big Number's Secondary Metric leaves its conditional
      // formatting rules behind, and with one metric every rule colors the
      // main number. Drop them here: the formatting control lives on the
      // Customize tab, which may never have been mounted.
      const prunedFormattingControls: Record<string, ExtendedControlState> = {};
      const clearedSecondary = state.form_data.secondary_metric as
        | QueryFormMetric
        | undefined;
      if (
        controlName === 'secondary_metric' &&
        vizType === VizType.BigNumberTotal &&
        !value &&
        clearedSecondary &&
        controlsTyped.conditional_formatting
      ) {
        const clearedLabel = getMetricLabel(clearedSecondary);
        const primaryMetric = new_form_data.metric as
          | QueryFormMetric
          | undefined;
        const primaryLabel = primaryMetric
          ? getMetricLabel(primaryMetric)
          : undefined;
        const rules = ensureIsArray(
          new_form_data.conditional_formatting as
            | { column?: string }[]
            | undefined,
        );
        const keptRules = rules.filter(
          rule =>
            clearedLabel === primaryLabel || rule?.column !== clearedLabel,
        );
        if (keptRules.length !== rules.length) {
          new_form_data.conditional_formatting = keptRules;
          prunedFormattingControls.conditional_formatting = {
            ...controlsTyped.conditional_formatting,
            value: keptRules,
          } as ExtendedControlState;
        }
      }

      const dependantControls = Object.entries(controlsTyped)
        .filter(
          ([key, item]) =>
            // A control is never its own dependant. Rebuilding one here uses
            // the value held *before* this action, so a control that named
            // itself would overwrite the value this action just set -- the
            // control and `form_data` would then disagree for the rest of the
            // session, and the query is built from the controls. Recomputing a
            // control's own derived props belongs in `shouldMapStateToProps`.
            key !== controlName &&
            (clearedSortControls.includes(key) ||
              (Array.isArray(item?.validationDependencies) &&
                item.validationDependencies.includes(controlName))),
        )
        .map(([key, item]) => ({
          controlState: item,
          dependantControlName: key,
        }));

      let updatedControlStates: Record<string, ExtendedControlState> = {};
      if (dependantControls.length > 0) {
        const updatedControls = dependantControls.map(
          ({ controlState, dependantControlName }) => {
            // overwrite state form data with current control value as the redux state will not
            // have latest action value
            const overWrittenState = {
              ...state,
              form_data: {
                // Query-mode validation precedes restoration of stashed fields.
                ...(controlName === 'query_mode' ? state.hiddenFormData : {}),
                ...state.form_data,
                [controlName]: value,
                ...clearedSortValues,
              },
            };

            return {
              // Re run validation for dependent controls
              controlState: getControlStateFromControlConfig(
                controlState as Parameters<
                  typeof getControlStateFromControlConfig
                >[0],
                overWrittenState as Parameters<
                  typeof getControlStateFromControlConfig
                >[1],
                (dependantControlName in clearedSortValues
                  ? null
                  : controlState?.value) as JsonValue | undefined,
              ),
              dependantControlName,
            };
          },
        );

        updatedControlStates = updatedControls.reduce(
          (
            acc: Record<string, ExtendedControlState>,
            { controlState, dependantControlName },
          ) => {
            acc[dependantControlName] = {
              ...controlState,
            } as ExtendedControlState;
            return acc;
          },
          {},
        );
      }

      return {
        ...state,
        compatibility: isVizSwitch ? { status: 'idle' } : state.compatibility,
        form_data: new_form_data as QueryFormData,
        triggerRender: control.renderTrigger && !hasErrors,
        controls: {
          ...currentControlsState,
          ...(controlConfig && {
            [controlName]: {
              ...control,
              validationErrors: errors,
            },
          }),
          ...rerenderedControls,
          ...updatedControlStates,
          ...prunedFormattingControls,
        } as ControlStateMapping,
      };
    },
    [actions.SET_EXPLORE_CONTROLS]() {
      const typedAction = action as SetExploreControlsAction;
      return {
        ...state,
        controls: getControlsState(
          state as Parameters<typeof getControlsState>[0],
          typedAction.formData,
        ) as ControlStateMapping,
      };
    },
    [actions.SET_FORM_DATA]() {
      const typedAction = action as SetFormDataAction;
      return {
        ...state,
        form_data: typedAction.formData,
      };
    },
    [actions.UPDATE_CHART_TITLE]() {
      const typedAction = action as UpdateChartTitleAction;
      return {
        ...state,
        sliceName: typedAction.sliceName,
      };
    },
    [actions.SET_SAVE_ACTION]() {
      const typedAction = action as SetSaveActionAction;
      return {
        ...state,
        saveAction: typedAction.saveAction,
      };
    },
    [actions.CREATE_NEW_SLICE]() {
      const typedAction = action as CreateNewSliceAction;
      return {
        ...state,
        slice: typedAction.slice,
        controls: getControlsState(
          state as Parameters<typeof getControlsState>[0],
          typedAction.form_data,
        ) as ControlStateMapping,
        can_add: typedAction.can_add,
        can_download: typedAction.can_download,
        can_overwrite: typedAction.can_overwrite,
      };
    },
    [actions.SET_STASH_FORM_DATA]() {
      const typedAction = action as SetStashFormDataAction;
      const { form_data, hiddenFormData } = state;
      const { fieldNames, isHidden } = typedAction;
      if (isHidden) {
        return {
          ...state,
          hiddenFormData: {
            ...hiddenFormData,
            ...pick(form_data, fieldNames as string[]),
          },
          form_data: omit(form_data, fieldNames as string[]) as QueryFormData,
        };
      }

      const restoredField = pick(
        hiddenFormData,
        fieldNames as string[],
      ) as Partial<QueryFormData>;
      return Object.keys(restoredField).length === 0
        ? state
        : {
            ...state,
            form_data: {
              ...form_data,
              ...restoredField,
            } as QueryFormData,
            hiddenFormData: omit(
              hiddenFormData,
              fieldNames as string[],
            ) as Partial<QueryFormData>,
          };
    },
    [actions.SLICE_UPDATED]() {
      const typedAction = action as SliceUpdatedAction;
      const getEditorId = (editor: EditorItem): number => {
        if (typeof editor === 'number') return editor;
        return 'value' in editor ? editor.value : editor.id;
      };
      const getEditorLabel = (editor: EditorItem): string | null =>
        typeof editor === 'number' ? null : editor.label;
      return {
        ...state,
        slice: {
          ...state.slice,
          ...typedAction.slice,
          editors: typedAction.slice.editors
            ? typedAction.slice.editors.map(getEditorId)
            : null,
        } as Slice,
        sliceName: typedAction.slice.slice_name ?? state.sliceName,
        metadata: {
          ...state.metadata,
          editors: typedAction.slice.editors
            ? (typedAction.slice.editors
                .map(getEditorLabel)
                .filter((x): x is string => x !== null) as string[])
            : null,
        },
      };
    },
    [actions.SET_FORCE_QUERY]() {
      const typedAction = action as SetForceQueryAction;
      return {
        ...state,
        force: typedAction.force,
      };
    },
    [actions.SET_COMPATIBILITY]() {
      const typedAction = action as SetCompatibilityAction;
      // Fencing an already idle result must not produce a new Explore state.
      if (
        typedAction.compatibility.status === 'idle' &&
        state.compatibility?.status === 'idle'
      ) {
        return state;
      }
      return {
        ...state,
        compatibility: typedAction.compatibility,
        controls:
          state.controls.time_grain_sqla &&
          state.datasource?.type === 'semantic_view'
            ? {
                ...state.controls,
                time_grain_sqla: {
                  ...state.controls.time_grain_sqla,
                  ...semanticGrainProps({
                    ...state,
                    compatibility: typedAction.compatibility,
                  }),
                },
              }
            : state.controls,
      };
    },
    [actions.UPDATE_EXPLORE_CHART_STATE]() {
      const typedAction = action as UpdateExploreChartStateAction;
      return {
        ...state,
        chartStates: {
          ...state.chartStates,
          [typedAction.chartId]: {
            chartId: typedAction.chartId,
            state: typedAction.chartState,
            lastModified: typedAction.lastModified,
          },
        },
      };
    },
    [SET_EXPLORE_TIME_RANGE_LIMITS]() {
      const typedAction = action as Extract<
        TimeRangeLimitsAction,
        { type: typeof SET_EXPLORE_TIME_RANGE_LIMITS }
      >;
      return {
        ...state,
        timeRangeLimits: typedAction.limits,
      };
    },
    [SET_TIME_RANGE_CHECK]() {
      const { check } = action as Extract<
        TimeRangeLimitsAction,
        { type: typeof SET_TIME_RANGE_CHECK }
      >;
      return {
        ...state,
        controls: applyTimeRangeCheckErrors(
          state.controls,
          state.timeRangeCheck?.controlErrors ?? {},
          check.controlErrors,
        ),
        timeRangeCheck: check,
      };
    },
    [SET_TIME_RANGE_RUN_ON_VALID]() {
      const { run } = action as Extract<
        TimeRangeLimitsAction,
        { type: typeof SET_TIME_RANGE_RUN_ON_VALID }
      >;
      return {
        ...state,
        timeRangeRunOnValid: run,
      };
    },
    [REQUEST_TIME_RANGE_FOCUS]() {
      const { request } = action as Extract<
        TimeRangeLimitsAction,
        { type: typeof REQUEST_TIME_RANGE_FOCUS }
      >;
      return {
        ...state,
        timeRangeFocusRequest: request,
      };
    },
    [HYDRATE_EXPLORE]() {
      const typedAction = action as HydrateExplore;
      const exploreData = typedAction.data.explore;
      return {
        ...exploreData,
      } as ExploreState;
    },
  };
  if (action.type in actionHandlers) {
    return actionHandlers[action.type]() as ExploreState;
  }
  return state;
}
