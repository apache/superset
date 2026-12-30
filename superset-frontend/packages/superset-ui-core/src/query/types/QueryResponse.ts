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
import { GenericDataType } from '@apache-superset/core/common';
import { TimeseriesDataRecord } from '../../chart';
import { AnnotationData } from './AnnotationLayer';

/**
 * Primitive types for data field values.
 */
export type DataRecordValue = number | string | boolean | Date | null | bigint;

/**
 * Semantic containment-cache provenance of one query: HIT when every semantic
 * query behind it (main plus time offsets) was served from containment, MISS
 * when none was, MIXED when only some were.
 */
export type SemanticCacheStatus = 'HIT' | 'MISS' | 'MIXED';

export interface DataRecord {
  [key: string]: DataRecordValue;
}

export interface ChartDataQueryTiming {
  query_planning_ms: number | null;
  cache_resolution_ms: number | null;
  data_acquisition_ms: number | null;
  payload_assembly_ms: number | null;
  total_ms: number;
}

export interface ChartDataTiming {
  version: 1;
  query: ChartDataQueryTiming;
}

/**
 * Queried data for charts. The `queries` field from `POST /chart/data`.
 * See superset/charts/schemas.py for the class of the same name.
 */
export interface ChartDataResponseResult {
  /**
   * Data for the annotation layer.
   */
  annotation_data: AnnotationData | null;
  cache_key: string | null;
  cache_timeout: number | null;
  cached_dttm: string | null;
  /**
   * UTC timestamp when the query was executed (ISO 8601 format).
   * For cached queries, this is when the original query ran.
   */
  queried_dttm: string | null;
  /**
   * Array of data records as dictionary
   */
  data: DataRecord[];
  /**
   * Name of each column, for retaining the order of the output columns.
   */
  colnames: string[];
  /**
   * Labels of each column, for display purpose.
   */
  collabels: string[];
  /**
   * Generic data types, based on the final output pandas dataframe.
   */
  coltypes: GenericDataType[];
  /**
   * IANA time zone of each column whose times are on the clock of the dataset.
   * Those times are wall clock times, sent as if they were UTC.
   */
  column_timezones?: Record<string, string>;
  /**
   * Columns of `column_timezones` that hold instants instead, because an hour
   * repeats in them.
   */
  instant_columns?: string[];
  /**
   * Columns of `column_timezones` that hold time buckets longer than an hour. When
   * clocks repeat the start of such a bucket, it starts at the first of the two times.
   */
  long_bucket_columns?: string[];
  error: string | null;
  is_cached: boolean;
  semantic_cache_status?: SemanticCacheStatus | null;
  query: string;
  rowcount: number;
  sql_rowcount: number;
  stacktrace: string | null;
  status:
    | 'stopped'
    | 'failed'
    | 'pending'
    | 'running'
    | 'scheduled'
    | 'success'
    | 'timed_out';
  from_dttm: number | null;
  to_dttm: number | null;
  // TODO(hainenber): define proper type for below attributes
  rejected_filters?: any[];
  applied_filters?: any[];
  warning?: string | null;
  /**
   * Detected ISO 4217 currency code when AUTO mode is used.
   * Returns the currency code if all filtered data contains a single currency,
   * or null if multiple currencies are present.
   */
  detected_currency?: string | null;
  /**
   * Versioned query lifecycle timing in milliseconds.
   */
  timing?: ChartDataTiming;
}

export interface TimeseriesChartDataResponseResult extends ChartDataResponseResult {
  data: TimeseriesDataRecord[];
  label_map: Record<string, string[]>;
}

/**
 * Query response from /api/v1/chart/data
 */
export interface ChartDataResponse {
  queries: ChartDataResponseResult[];
}
