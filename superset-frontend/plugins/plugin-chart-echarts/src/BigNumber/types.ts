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

import type { EChartsCoreOption } from 'echarts/core';
import {
  ChartDataResponseResult,
  ContextMenuFilters,
  DataRecordValue,
  QueryFormData,
  QueryFormMetric,
  TimeFormatter,
  ValueFormatter,
} from '@superset-ui/core';
import { ColorFormatters } from '@superset-ui/chart-controls';
import { BaseChartProps, Refs } from '../types';

export interface BigNumberDatum {
  [key: string]: number | string | null;
}

export type HeaderAlignment = 'left' | 'center' | 'right';

export type BigNumberBaseFormData = QueryFormData & {
  metric?: QueryFormMetric;
  yAxisFormat?: string;
  forceTimestampFormatting?: boolean;
  headerAlignment?: HeaderAlignment;
};

export type BigNumberTotalFormData = BigNumberBaseFormData & {
  secondaryMetric?: QueryFormMetric | null;
  secondaryMetricSeparator?: string;
};

export type BigNumberWithTrendlineFormData = BigNumberBaseFormData & {
  colorPicker: {
    r: number;
    g: number;
    b: number;
  };
  compareLag?: string | number;
  xAxis: string;
  showXAxis?: boolean;
  showXAxisMinMaxLabels?: boolean;
  showYAxis?: boolean;
  showYAxisMinMaxLabels?: boolean;
};

export interface BigNumberTotalChartDataResponseResult extends ChartDataResponseResult {
  data: BigNumberDatum[];
}

export type BigNumberTotalChartProps =
  BaseChartProps<BigNumberTotalFormData> & {
    formData: BigNumberTotalFormData;
    queriesData: BigNumberTotalChartDataResponseResult[];
  };

export type BigNumberWithTrendlineChartProps =
  BaseChartProps<BigNumberWithTrendlineFormData> & {
    formData: BigNumberWithTrendlineFormData;
  };

export type TimeSeriesDatum = [number, number | null];

export interface SecondaryMetricDisplay {
  value: DataRecordValue | null;
  formatter: ValueFormatter | TimeFormatter;
  label?: string;
  separator?: string;
}

export type BigNumberVizProps = {
  className?: string;
  width: number;
  height: number;
  bigNumber?: DataRecordValue;
  bigNumberFallback?: TimeSeriesDatum;
  secondaryMetric?: SecondaryMetricDisplay;
  headerFormatter: ValueFormatter | TimeFormatter;
  formatTime?: TimeFormatter;
  metricName?: string;
  friendlyMetricName?: string;
  metricNameFontSize?: number;
  showMetricName?: boolean;
  headerFontSize: number;
  kickerFontSize?: number;
  subheader?: string;
  subtitle: string;
  subheaderFontSize: number;
  subtitleFontSize: number;
  showTimestamp?: boolean;
  showTrendLine?: boolean;
  startYAxisAtZero?: boolean;
  timeRangeFixed?: boolean;
  timestamp?: DataRecordValue;
  trendLineData?: TimeSeriesDatum[];
  mainColor?: string;
  echartOptions?: EChartsCoreOption;
  isRefreshing?: boolean;
  onContextMenu?: (
    clientX: number,
    clientY: number,
    filters?: ContextMenuFilters,
  ) => void;
  xValueFormatter?: TimeFormatter;
  formData?: BigNumberWithTrendlineFormData;
  refs: Refs;
  colorThresholdFormatters?: ColorFormatters;
  colorThresholdValues?: Record<string, number | null>;
  headerAlignment?: HeaderAlignment;
};
