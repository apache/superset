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
import { JsonObject, LatestQueryFormData, QueryData } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import type { ChartStatus, Datasource } from 'src/explore/types';

export enum ResultTypes {
  Results = 'results',
  Samples = 'samples',
}

type SetForceQueryAction = (force: boolean) => void;
export interface DataTablesPaneProps {
  queryFormData: LatestQueryFormData;
  datasource: Datasource;
  queryForce: boolean;
  ownState?: JsonObject;
  chartStatus: ChartStatus | null;
  onCollapseChange: (isOpen: boolean) => void;
  errorMessage?: React.ReactNode;
  setForceQuery: SetForceQueryAction;
  canDownload: boolean;
  queriesResponse?: QueryData[] | null;
  dashboardId?: number;
}

export interface ResultsPaneProps {
  isRequest: boolean;
  queryFormData: LatestQueryFormData;
  queryForce: boolean;
  ownState?: JsonObject;
  errorMessage?: React.ReactNode;
  setForceQuery?: SetForceQueryAction;
  dataSize?: number;
  // reload OriginalFormattedTimeColumns from localStorage when isVisible is true
  isVisible?: boolean; // Visibility is managed by the parent tab container
  canDownload: boolean;
  // Optional map of column/metric name -> verbose label
  columnDisplayNames?: Record<string, string>;
  queriesResponse?: QueryData[] | null;
}

export interface SamplesPaneProps {
  isRequest: boolean;
  datasource: Datasource;
  queryFormData: LatestQueryFormData;
  queryForce: boolean;
  setForceQuery?: SetForceQueryAction;
  isVisible: boolean;
  canDownload: boolean;
  dashboardId?: number;
}

export interface DrillControlsProps {
  onDownloadCSV?: () => void;
  onDownloadXLSX?: () => void;
  onReload?: () => void;
}

export interface TableControlsProps extends DrillControlsProps {
  data: Record<string, any>[];
  // {datasource.id}__{datasource.type}, eg: 1__table
  datasourceId?: string;
  onInputChange: (input: string) => void;
  filterText?: string;
  columnNames: string[];
  // Header labels for Copy, in the same order as `columnNames`
  columnLabels?: string[];
  columnTypes: GenericDataType[];
  isLoading: boolean;
  rowcount: number;
  // More rows exist past `rowcount`, which is then shown as "N+ rows".
  rowcountIsLowerBound?: boolean;
  canDownload: boolean;
  rowLimit?: number;
  rowLimitOptions?: { value: number; label: string }[];
  // Effective result limit, capped by the chart's row limit.
  // Defaults to `rowLimit` and controls the "row limit reached" warning.
  effectiveRowLimit?: number;
  // Overrides RowCountLabel's default "chart" wording for panes (e.g.
  // samples) where the limit reached isn't the chart's own row_limit.
  limitReachedMessage?: React.ReactNode;
  onRowLimitChange?: (limit: number) => void;
}

export interface QueryResultInterface {
  colnames: string[];
  collabels: string[];
  coltypes: GenericDataType[];
  rowcount: number;
  data: Record<string, any>[][];
}

export interface SingleQueryResultPaneProp
  extends QueryResultInterface, DrillControlsProps {
  // {datasource.id}__{datasource.type}, eg: 1__table
  datasourceId?: string;
  isVisible: boolean;
  canDownload: boolean;
  // Optional map of column/metric name -> verbose label
  columnDisplayNames?: Record<string, string>;
  // The response's `label_map`, used to label pivoted multi-metric columns
  labelMap?: Record<string, string[]>;
  rowLimit?: number;
  rowLimitOptions?: { value: number; label: string }[];
  effectiveRowLimit?: number;
  // Overrides RowCountLabel's default "chart" wording when the pane's own
  // row-limit selector, not the chart's row_limit, is what capped the result.
  limitReachedMessage?: React.ReactNode;
  onRowLimitChange?: (limit: number) => void;
  // Re-request data sorted server-side; omitted when the result fits within the
  // row limit and client-side sorting is already exact.
  onServerSort?: (orderby: [string, boolean][]) => void;
  // The order rows arrive in with no sort applied, shown as the grid's
  // initial sort state.
  defaultSort?: [string, boolean][];
  // Changing it remounts only the grid, resetting its sort state while the
  // search text and measured height are kept.
  gridResetKey?: number;
  // True while a re-sort/refetch is in flight; surfaced in-place so the grid
  // stays mounted (and keeps its sort state) instead of being replaced.
  isLoading?: boolean;
}
