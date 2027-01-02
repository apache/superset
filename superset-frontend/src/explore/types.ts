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
import {
  QueryData,
  QueryFormData,
  AnnotationData,
  AdhocMetric,
  JsonObject,
  LatestQueryFormData,
} from '@superset-ui/core';
import {
  SemanticDimensionSupport,
  ColumnMeta,
  ControlStateMapping,
  Dataset,
} from '@superset-ui/chart-controls';
import { DatabaseObject } from 'src/views/CRUD/types';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { Slice } from 'src/types/Chart';
import type {
  ExploreLimitsPayload,
  ExploreTimeRangeCheck,
  ExploreTimeRangeLimits,
  TimeRangeFocusRequest,
  TimeRangeRunOnValid,
} from 'src/explore/actions/timeRangeLimitsActions';

export type SaveActionType = 'overwrite' | 'saveas';

export enum ChartStatusType {
  overwrite = 'overwrite',
  saveas = 'saveas',
}

export type ChartStatus =
  | 'loading'
  | 'rendered'
  | 'failed'
  | 'stopped'
  | 'success';

export interface ChartState {
  id: number;
  annotationData?: AnnotationData;
  annotationError?: Record<string, string>;
  annotationQuery?: Record<string, AbortController>;
  chartAlert: string | null;
  chartStatus: ChartStatus | null;
  chartStackTrace?: string | null;
  chartUpdateEndTime: number | null;
  chartUpdateStartTime: number;
  lastRendered: number;
  latestQueryFormData: LatestQueryFormData;
  sliceFormData: QueryFormData | null;
  queryController: AbortController | null;
  /** Client-generated id of the in-flight query, used to cancel it server-side. */
  latestQueryId?: string;
  queriesResponse: QueryData[] | null;
  triggerQuery: boolean;
}

export type OptionSortType = Partial<
  ColumnMeta & AdhocMetric & { saved_metric_name: string }
>;

export type Datasource = Dataset & {
  /** A dataset-scoped validation error from dashboard metadata loading. */
  metadata_error?: string;
  database?: DatabaseObject;
  /** The parent resource that owns this datasource (database or semantic layer). */
  parent?: { name: string };
  datasource?: string;
  catalog?: string | null;
  schema?: string;
  is_sqllab_view?: boolean;
  extra?: string | object;
  /**
   * False when the datasource (e.g. a semantic view) doesn't model raw rows
   * and therefore can't return a row sample. Defaults to true on the server
   * side; missing here means the explore UI keeps current behavior.
   */
  supports_samples?: boolean;
  /**
   * False when the datasource doesn't model raw rows and therefore can't
   * answer a drill-to-detail query. Tracked separately from
   * ``supports_samples`` so the two capabilities can diverge.
   */
  supports_drill_to_detail?: boolean;
};

/**
 * A chart's own time scope, which the Explore endpoint computes for SQL
 * datasets: whether its time columns are known without a dashboard Time
 * Column, the x-axis and main datetime columns, its Time Column, and the x-axis
 * column whose time filter a Time Column override replaces.
 */
export interface ExploreTimeScope {
  known: boolean;
  columns: string[];
  time_column: string | null;
  axis_time_column: string | null;
  /** The same for query B of a Mixed Timeseries chart. */
  secondary?: ExploreTimeScope | null;
}

export interface ExplorePageInitialData {
  dataset: Dataset;
  form_data: QueryFormData;
  time_scope?: ExploreTimeScope | null;
  slice: Slice | null;
  metadata?: {
    created_on_humanized: string;
    changed_on_humanized: string;
    editors: string[];
    created_by?: string;
    changed_by?: string;
    color_namespace?: string;
    dashboards?: {
      id: number;
      dashboard_title: string;
    }[];
  };
  saveAction?: SaveActionType | null;
  time_range_limits?: ExploreLimitsPayload;
}

export interface ExploreResponsePayload {
  result: ExplorePageInitialData & {
    message: string;
    chartState?: JsonObject;
  };
}

/**
 * Picker modes a column control can offer. Mirrors the tab keys used by
 * ColumnSelectPopover.
 */
export type ColumnPickerMode = 'saved' | 'simple' | 'sqlExpression';

/** Host operation names exposed by the optional datasource declaration. */
export const EXPLORABLE_OPERATIONS = [
  'RAW_ROWS',
  'ADHOC_METRICS',
  'ROW_SAMPLE',
  'FILTERED_ROWS',
  'SQL_HANDOFF',
] as const;

export type ExplorableOperation = (typeof EXPLORABLE_OPERATIONS)[number];

/**
 * Provider-neutral column-picker behavior derived from datasource metadata.
 *
 * This is the anti-corruption boundary between datasource payloads (for
 * example `semantic_view_features`) and the generic Explore picker: picker
 * components consume these capabilities and must not read provider metadata
 * directly.
 */
export interface ColumnPickerCapabilities {
  /** Optional host declaration; absent metadata retains legacy behavior. */
  operations?: ExplorableOperation[];
  /**
   * How expression-less datasource columns are classified in the picker:
   * 'expression' keeps the existing split (truthy expression → Saved),
   * 'saved' presents every dimension as a Saved option.
   */
  dimensionClassification: 'expression' | 'saved';
  /** Picker modes rendered as visible but disabled. */
  disabledModes: ColumnPickerMode[];
  /** Whether a failed compatibility request shows non-blocking feedback. */
  showCompatibilityFailure: boolean;
}

/**
 * Discriminated result of the latest metric/dimension compatibility request,
 * making loading, failure, and a valid empty result mutually exclusive.
 */
export type CompatibilityResult =
  | { status: 'idle' }
  | { status: 'loading' }
  | {
      status: 'unknown';
      dimensionSupport?: Record<string, SemanticDimensionSupport>;
    }
  | {
      status: 'verified';
      expiresAt?: number;
      metrics: string[];
      dimensions: string[];
      dimensionSupport?: Record<string, SemanticDimensionSupport>;
    }
  | { status: 'failed' };

export interface ExplorePageState {
  user: UserWithPermissionsAndRoles;
  common: {
    conf: JsonObject;
    locale: string;
  };
  charts: { [key: number]: ChartState };
  datasources: { [key: string]: Dataset };
  explore: {
    can_add: boolean;
    can_download: boolean;
    can_export_image: boolean;
    can_copy_clipboard: boolean;
    can_overwrite: boolean;
    isDatasourceMetaLoading: boolean;
    isStarred: boolean;
    triggerRender: boolean;
    // duplicate datasource in exploreState - it's needed by getControlsState
    datasource: Dataset;
    controls: ControlStateMapping;
    form_data: QueryFormData;
    hiddenFormData?: Partial<QueryFormData>;
    slice: Slice;
    controlsTransferred: string[];
    // Set by hydrateExplore from getUrlParam(URL_PARAMS.standalone), so it is the
    // coerced numeric mode (or null when absent/unparseable), not the backend's
    // boolean `is_standalone_mode()`. See ExploreViewContainer's mapStateToProps.
    standalone: number | null;
    force: boolean;
    common: JsonObject;
    compatibility?: CompatibilityResult;
    timeRangeLimits?: ExploreTimeRangeLimits;
    timeRangeCheck?: ExploreTimeRangeCheck;
    timeRangeRunOnValid?: TimeRangeRunOnValid | null;
    timeRangeFocusRequest?: TimeRangeFocusRequest | null;
  };
  sliceEntities?: JsonObject; // propagated from Dashboard view
}

export interface TabNode {
  value: string;
  title: string;
  parents: string[];
  children?: TabNode[];
}

export interface TabTreeNode {
  value: string;
  title: string;
  key: string;
  children?: TabTreeNode[];
}
