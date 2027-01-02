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
import type { OptionName } from 'echarts/types/src/util/types';
import {
  AnnotationLayer,
  AxisType,
  ContributionType,
  QueryFormData,
  QueryFormMetric,
  TimeFormatter,
  TimeGranularity,
  TooltipTruncationMode,
} from '@superset-ui/core';
import {
  BaseChartProps,
  BaseTransformedProps,
  ContextMenuTransformedProps,
  CrossFilterTransformedProps,
  HighlightFormData,
  LabelPositionEnum,
  LegendFormData,
  LegendOrientation,
  StackType,
  TitleFormData,
} from '../types';

export enum OrientationType {
  Vertical = 'vertical',
  Horizontal = 'horizontal',
}

export enum EchartsTimeseriesSeriesType {
  Line = 'line',
  Scatter = 'scatter',
  Smooth = 'smooth',
  Bar = 'bar',
  Start = 'start',
  Middle = 'middle',
  End = 'end',
}

export enum BarValueLabelPosition {
  Auto = 'auto',
  InsideEnd = 'insideEnd',
  OutsideEnd = 'outsideEnd',
  InsideCenter = 'insideCenter',
  InsideBase = 'insideBase',
}

export type EchartsTimeseriesFormData = QueryFormData & {
  annotationLayers: AnnotationLayer[];
  area: boolean;
  colorScheme?: string;
  connectNulls?: boolean;
  timeShiftColor?: boolean;
  contributionMode?: ContributionType;
  forecastEnabled: boolean;
  forecastPeriods: number;
  forecastInterval: number;
  forecastSeasonalityDaily: null;
  forecastSeasonalityWeekly: null;
  forecastSeasonalityYearly: null;
  logAxis: boolean;
  markerEnabled: boolean;
  markerSize: number;
  maxMarkerSize?: number;
  minMarkerSize?: number;
  metrics: QueryFormMetric[];
  tooltipMetrics?: QueryFormMetric[];
  minorSplitLine: boolean;
  minorTicks: boolean;
  gridlines: boolean;
  axisTicks: boolean;
  valueAxisLabels: boolean;
  opacity: number;
  orderDesc: boolean;
  rowLimit: number;
  seriesType: EchartsTimeseriesSeriesType;
  size?: QueryFormMetric;
  stack: StackType;
  stackDimension: string;
  timeCompare?: string[];
  tooltipTimeFormat?: string;
  showTooltipTotal?: boolean;
  showTooltipPercentage?: boolean;
  tooltipTruncation?: TooltipTruncationMode;
  truncateXAxis: boolean;
  truncateYAxis: boolean;
  yAxisFormat?: string;
  xAxisForceCategorical?: boolean;
  xAxisContinuousNumeric?: boolean;
  xAxisTimeFormat?: string;
  xAxisNumberFormat?: string;
  timeGrainSqla?: TimeGranularity;
  forceMaxInterval?: boolean;
  xAxisMinInterval?: number | string | null;
  yAxisMinInterval?: number | string | null;
  xAxisBounds: [number | undefined | null, number | undefined | null];
  yAxisBounds: [number | undefined | null, number | undefined | null];
  zoomable: boolean;
  richTooltip: boolean;
  xAxisLabelRotation: number;
  xAxisLabelInterval: number | string;
  showValue: boolean;
  valueLabelPosition: BarValueLabelPosition;
  /**
   * Where the data label sits relative to its data point, applied when
   * `showValue` is on.
   *
   * `'auto'` keeps the orientation-aware default the chart used before this
   * control existed: `Right` for a horizontal chart, `Top` otherwise. It is
   * also the value every chart saved before then resolves to, so the default
   * must stay `'auto'` for those to keep rendering as they did.
   */
  labelPosition?: LabelPositionEnum | 'auto';
  onlyTotal: boolean;
  /** Draw a dashed line at the mean height of the visible bars. */
  showAverageLine?: boolean;
  showExtraControls: boolean;
  percentageThreshold: number;
  colorByPrimaryAxis?: boolean;
  orientation?: OrientationType;
} & LegendFormData &
  HighlightFormData &
  TitleFormData;

export interface EchartsTimeseriesChartProps extends BaseChartProps<EchartsTimeseriesFormData> {
  formData: EchartsTimeseriesFormData;
}

export type TimeseriesLegendLineType = 'solid' | 'dashed' | 'dotted' | number[];

/** What the legend draws for an item: the icon the ECharts legend would use for the series. */
export type TimeseriesLegendIcon = { opacity: number } & (
  | { shape: 'box' }
  | { shape: 'symbol'; symbol: string }
  | {
      shape: 'line';
      lineType: TimeseriesLegendLineType;
      lineWidth: number;
      symbol: string;
      /** The symbol's own opacity (ECharts uses itemStyle.opacity); 0 hides it. */
      symbolOpacity: number;
    }
);

export type TimeseriesLegendItem = {
  color: string;
  icon: TimeseriesLegendIcon;
  interactive: boolean;
  name: string;
  selected: boolean;
};

export type TimeseriesCustomLegend = {
  grid: {
    bottom: number | string;
    top: number | string;
  };
  items: TimeseriesLegendItem[];
  orientation: LegendOrientation;
  showSelectors: boolean;
};

export type TimeseriesChartTransformedProps =
  BaseTransformedProps<EchartsTimeseriesFormData> &
    ContextMenuTransformedProps &
    CrossFilterTransformedProps & {
      customLegend?: TimeseriesCustomLegend;
      legendData?: OptionName[];
      isRefreshing?: boolean;
      xValueFormatter: TimeFormatter | StringConstructor;
      xAxis: {
        label: string;
        column?: string;
        type: AxisType;
        // Set if an hour repeats on the axis. See `RepeatedHourAxis`.
        toWallTime?: <T>(value: T) => T;
      };
      resolvedTimeGrain?: TimeGranularity;
      onFocusedSeries: (series: string | null) => void;
    };
