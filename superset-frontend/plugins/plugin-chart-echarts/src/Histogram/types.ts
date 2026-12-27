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
  DataRecordValue,
  QueryFormColumn,
  QueryFormData,
} from '@superset-ui/core';
import { BaseChartProps, BaseTransformedProps } from '../types';
import { HistogramBin } from './crossFilter';

export type HistogramFormData = QueryFormData & {
  bins: number;
  column: QueryFormColumn | QueryFormColumn[];
  colorScheme?: string;
  cumulative: boolean;
  normalize: boolean;
  sliceId: number;
  showLegend: boolean;
  showSelectorLegend: boolean;
  showValue: boolean;
  xAxisFormat: string;
  xAxisTitle: string;
  yAxisFormat: string;
  yAxisLogScale?: boolean;
  yAxisTitle: string;
};

export interface HistogramChartProps extends BaseChartProps<HistogramFormData> {
  formData: HistogramFormData;
}

export type HistogramTransformedProps =
  BaseTransformedProps<HistogramFormData> & {
    onFocusedSeries: (index: number | undefined) => void;
    /** Bin edges aligned with the x-axis categories. */
    bins: HistogramBin[];
    /** Raw groupby values aligned with each bar series. */
    seriesGroupby: DataRecordValue[][];
  };
