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
  QueryFormColumn,
  QueryFormData,
  QueryFormMetric,
} from '@superset-ui/core';
import {
  BaseChartProps,
  BaseTransformedProps,
  ContextMenuTransformedProps,
  CrossFilterTransformedProps,
} from '../types';
import { DEFAULT_LEGEND_FORM_DATA } from '../constants';

export type AxisTickLineStyle = {
  width: number;
  color: string;
};

export type EchartsGaugeFormData = QueryFormData & {
  colorScheme?: string;
  groupby: QueryFormColumn[];
  metric?: string;
  rowLimit: number;
  minVal: number | null;
  maxVal: number | null;
  /** Metric whose value sets the axis min; overrides minVal when present */
  minMetric?: QueryFormMetric | null;
  /** Metric whose value sets the axis max; overrides maxVal when present */
  maxMetric?: QueryFormMetric | null;
  fontSize: number;
  numberFormat: string;
  animation: boolean;
  showProgress: boolean;
  overlap: boolean;
  roundCap: boolean;
  showAxisLabel: boolean | null;
  showAxisTick: boolean;
  showSplitLine: boolean;
  splitNumber: number;
  startAngle: number;
  endAngle: number;
  showPointer: boolean;
  /** Read interval bounds as percentages of the axis range */
  intervalsRelative: boolean;
  intervals: string;
  /**
   * @deprecated Legacy 1-indexed positions into `colorScheme`, e.g. "1,2,4".
   * Superset versions before `intervalColors` existed stored interval colors
   * this way. Still read at render time (see
   * `transformProps.ts#getIntervalBoundsAndColors`) so charts saved with
   * this shape keep rendering identically without a migration.
   */
  intervalColorIndices: string;
  /**
   * Real hex/rgb colors for each interval band, positionally matched to the
   * bounds parsed from `intervals`. Authored via the `IntervalColorsControl`
   * control panel row. Takes precedence over `intervalColorIndices` when
   * present.
   */
  intervalColors?: string[];
  valueFormatter: string;
};

export const DEFAULT_FORM_DATA: Partial<EchartsGaugeFormData> = {
  ...DEFAULT_LEGEND_FORM_DATA,
  groupby: [],
  rowLimit: 10,
  minVal: null,
  maxVal: null,
  fontSize: 15,
  numberFormat: 'SMART_NUMBER',
  animation: true,
  showProgress: true,
  overlap: true,
  roundCap: false,
  showAxisLabel: true,
  showAxisTick: false,
  showSplitLine: false,
  splitNumber: 10,
  startAngle: 225,
  endAngle: -45,
  showPointer: true,
  intervals: '',
  intervalsRelative: false,
  intervalColorIndices: '',
  intervalColors: [],
  valueFormatter: '{value}',
};

export interface EchartsGaugeChartProps extends BaseChartProps<EchartsGaugeFormData> {
  formData: EchartsGaugeFormData;
}

export type GaugeChartTransformedProps =
  BaseTransformedProps<EchartsGaugeFormData> &
    ContextMenuTransformedProps &
    CrossFilterTransformedProps;
