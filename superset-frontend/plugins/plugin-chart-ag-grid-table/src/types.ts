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
import type {
  BasicColorFormatterType,
  ColorFormatters,
  CustomFormatter,
  DataColumnMeta,
  HeaderGroupConfig,
  TableColumnConfig,
  TotalsAggregate,
} from '@superset-ui/chart-controls';
import {
  NumberFormatter,
  TimeFormatter,
  TimeGranularity,
  QueryFormMetric,
  ChartProps,
  DataRecord,
  DataRecordFilters,
  QueryMode,
  ChartDataResponseResult,
  QueryFormData,
  SetDataMaskHook,
  CurrencyFormatter,
  JsonObject,
  Metric,
  AgGridChartState,
  ContextMenuFilters,
} from '@superset-ui/core';
import {
  ColDef,
  Column,
  IHeaderParams,
  CustomCellRendererProps,
} from '@superset-ui/core/components/ThemedAgGridReact';

// Re-export shared types used by internal plugin files that import from './types'
// Types used locally in this file - re-export from local binding
export type {
  BasicColorFormatterType,
  CustomFormatter,
  DataColumnMeta,
  TableColumnConfig,
};
// Types only re-exported, not used locally - direct re-export
export type { SearchOption, SortByItem } from '@superset-ui/chart-controls';

export interface TableChartData {
  records: DataRecord[];
  columns: string[];
}

export type TableChartFormData = QueryFormData & {
  align_pn?: boolean;
  color_pn?: boolean;
  include_time?: boolean;
  include_search?: boolean;
  query_mode?: QueryMode;
  page_length?: string | number | null; // null means auto-paginate
  metrics?: QueryFormMetric[] | null;
  percent_metrics?: QueryFormMetric[] | null;
  timeseries_limit_metric?: QueryFormMetric[] | QueryFormMetric | null;
  groupby?: QueryFormMetric[] | null;
  all_columns?: QueryFormMetric[] | null;
  order_desc?: boolean;
  show_cell_bars?: boolean;
  table_timestamp_format?: string;
  time_grain_sqla?: TimeGranularity;
  column_config?: Record<string, TableColumnConfig>;
  allow_rearrange_columns?: boolean;
  allow_render_html?: boolean;
  json_in_cell?: boolean;
  show_numbered_column?: boolean;
  header_groups?: HeaderGroupConfig[];
  zebra_striping?: boolean;
};

export interface TableChartProps extends ChartProps {
  ownCurrentState?: {
    pageSize?: number;
    currentPage?: number;
  };
  rawFormData: TableChartFormData;
  queriesData: ChartDataResponseResult[];
}

export interface AgGridTableChartTransformedProps<
  D extends DataRecord = DataRecord,
> {
  height: number;
  width: number;

  setDataMask: SetDataMaskHook;
  data: D[];
  columns: DataColumnMeta[];
  pageSize?: number;
  sortDesc?: boolean;
  includeSearch?: boolean;
  filters?: DataRecordFilters;
  emitCrossFilters?: boolean;
  allowRearrangeColumns?: boolean;
  allowRenderHtml?: boolean;
  jsonInCell: boolean;
  slice_id: number;
  serverPagination: boolean;
  rowCount: number;
  serverPaginationData: JsonObject;
  percentMetrics: string[];
  hasServerPageLengthChanged: boolean;
  serverPageLength: number;
  hasPageLength: boolean;
  timeGrain: TimeGranularity | undefined;
  isRawRecords: boolean;
  alignPositiveNegative: boolean;
  showCellBars: boolean;
  isUsingTimeComparison: boolean;
  colorPositiveNegative: boolean;
  totals: DataRecord | undefined;
  totalsAggregate: TotalsAggregate;
  showTotals: boolean;
  columnColorFormatters: ColorFormatters;
  basicColorFormatters?: { [Key: string]: BasicColorFormatterType }[];
  basicColorColumnFormatters?: { [Key: string]: BasicColorFormatterType }[];
  formData: TableChartFormData;
  metricSqlExpressions: Record<string, string>;
  // Custom labels of adhoc columns mapped to their SQL expressions, so
  // cross-filters name the expression instead of the label.
  columnLabelToNameMap?: Record<string, string>;
  rawSummaryColumns: string[];
  onChartStateChange?: (chartState: JsonObject) => void;
  chartState?: AgGridChartState;
  showNumberedColumn: boolean;
  headerGroups?: HeaderGroupConfig[];
  zebraStriping: boolean;
  onContextMenu?: (
    clientX: number,
    clientY: number,
    filters?: ContextMenuFilters,
  ) => void;
}

export interface SortState {
  colId: string;
  sort: 'asc' | 'desc' | null;
}

export type FilterInputPosition = 'first' | 'second' | 'unknown';

export interface AGGridFilterInstance {
  eGui?: HTMLElement;
  eConditionBodies?: HTMLElement[];
  eJoinAnds?: Array<{ eGui?: HTMLElement }>;
  eJoinOrs?: Array<{ eGui?: HTMLElement }>;
}

export interface CustomContext {
  initialSortState: SortState[];
  onColumnHeaderClicked: (args: { column: SortState }) => void;
  lastFilteredColumn?: string;
  lastFilteredInputPosition?: FilterInputPosition;
}

export interface CustomHeaderParams extends IHeaderParams {
  context: CustomContext;
  column: Column;
  slice_id: number;
}

export interface UserProvidedColDef extends ColDef {
  isMain?: boolean;
  timeComparisonKey?: string;
}

export interface CustomColDef extends ColDef {
  context?: {
    isMetric?: boolean;
    isPercentMetric?: boolean;
    isNumeric?: boolean;
  };
}

export type TableDataColumnMeta = DataColumnMeta & {
  config?: TableColumnConfig;
};

export interface InputColumn {
  key: string;
  label: string;
  dataType: number;
  isNumeric: boolean;
  isMetric: boolean;
  isPercentMetric: boolean;
  config: TableColumnConfig;
  formatter?:
    | TimeFormatter
    | NumberFormatter
    | CustomFormatter
    | CurrencyFormatter;
  originalLabel?: string;
  metricName?: string;
  description?: string;
  currencyCodeColumn?: string;
  // `false` when the dataset column is marked not filterable.
  isFilterable?: boolean;
}

export type ValueRange = [number, number] | null;

export type CellRendererProps = CustomCellRendererProps & {
  hasBasicColorFormatters: boolean | undefined;
  col: InputColumn;
  basicColorFormatters: {
    [Key: string]: BasicColorFormatterType;
  }[];
  valueRange: ValueRange;
  cellBarFormatters?: ColorFormatters;
  cellBarValueRange?: ValueRange;
  alignPositiveNegative: boolean;
  colorPositiveNegative: boolean;
  allowRenderHtml: boolean;
  jsonInCell: boolean;
  columns: InputColumn[];
};

export type Dataset = {
  changed_by?: {
    first_name: string;
    last_name: string;
  };
  created_by?: {
    first_name: string;
    last_name: string;
  };
  changed_on_humanized: string;
  created_on_humanized: string;
  description: string;
  table_name: string;
  editors: {
    first_name: string;
    last_name: string;
  }[];
  columns?: Column[];
  metrics?: Metric[];
  verbose_map?: Record<string, string>;
};
