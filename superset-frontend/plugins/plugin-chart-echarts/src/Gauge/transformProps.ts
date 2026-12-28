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
  QueryFormMetric,
  CategoricalColorNamespace,
  CategoricalColorScale,
  DataRecord,
  getMetricLabel,
  getColumnLabel,
  getValueFormatter,
  tooltipHtml,
} from '@superset-ui/core';
import type { EChartsCoreOption } from 'echarts/core';
import type { GaugeSeriesOption } from 'echarts/charts';
import type { GaugeDataItemOption } from 'echarts/types/src/chart/gauge/GaugeSeries';
import type { CallbackDataParams } from 'echarts/types/src/util/types';
import { range } from 'lodash-es';
import { parseNumbersList } from '../utils/controls';
import {
  DEFAULT_FORM_DATA as DEFAULT_GAUGE_FORM_DATA,
  EchartsGaugeFormData,
  AxisTickLineStyle,
  GaugeChartTransformedProps,
  EchartsGaugeChartProps,
} from './types';
import {
  defaultGaugeSeriesOption,
  INTERVAL_GAUGE_SERIES_OPTION,
  OFFSETS,
  FONT_SIZE_MULTIPLIERS,
} from './constants';
import { OpacityEnum } from '../constants';
import { getDefaultTooltip } from '../utils/tooltip';
import { Refs } from '../types';
import { getColtypesMapping } from '../utils/series';
import { getMetricValue, resolveBound } from '../utils/metricBounds';

export const getIntervalBoundsAndColors = (
  intervals: string,
  intervalColorIndices: string,
  intervalColors: string[] | undefined,
  colorFn: CategoricalColorScale,
  min: number,
  max: number,
  relative = false,
): Array<[number, string]> => {
  let intervalBoundsNonNormalized;
  try {
    intervalBoundsNonNormalized = parseNumbersList(intervals, ',');
  } catch (error) {
    intervalBoundsNonNormalized = [] as number[];
  }

  // ECharts expects bounds as fractions of the axis; relative bounds are
  // already percentages of it
  const intervalBounds = intervalBoundsNonNormalized.map(bound =>
    relative ? bound / 100 : (bound - min) / (max - min),
  );

  // New-style: `interval_colors` holds real hex/rgb colors chosen through
  // the Gauge control panel's per-interval `IntervalColorsControl`,
  // positionally matched to the bounds parsed from `intervals`. Prefer this
  // whenever it's populated.
  if (Array.isArray(intervalColors) && intervalColors.length > 0) {
    return intervalBounds.map((val, idx) => [
      val,
      // Wrap around the scheme for a bound past the end of `intervalColors`,
      // matching `IntervalColorsControl`'s own positional fallback exactly --
      // otherwise this and the editor's display disagree once there are more
      // bounds than colors in the chosen scheme, and editing any other band
      // would persist the wrong (undefined-turned-into-missing) color here.
      intervalColors[idx] || colorFn.colors[idx % (colorFn.colors.length || 1)],
    ]);
  }

  // Backward compatibility: charts saved before `interval_colors` existed
  // store `interval_color_indices`, a comma-separated list of 1-indexed
  // positions into the chart's categorical color scheme (e.g. "1,2,4")
  // instead of literal colors. Resolve those indices against the scheme
  // here -- exactly as this function always has -- so existing dashboards
  // keep rendering identically. No data migration is required: this
  // fallback runs every time such a chart is rendered.
  //
  // One deliberate difference: an unparseable index list (e.g. a trailing
  // comma, `1,2,`) used to discard the bounds along with the indices, so no
  // bands were drawn at all. The bounds are parsed on their own above and
  // survive, painted with the positional scheme colors, which is what
  // `IntervalColorsControl` shows for the same input.
  let intervalColorIndicesArray;
  try {
    intervalColorIndicesArray = parseNumbersList(intervalColorIndices, ',');
  } catch (error) {
    intervalColorIndicesArray = [] as number[];
  }
  const legacyColors = intervalColorIndicesArray.map(
    ind => colorFn.colors[(ind - 1) % colorFn.colors.length],
  );

  return intervalBounds.map((val, idx) => {
    const color = legacyColors[idx];
    return [val, color || colorFn.colors[idx]];
  });
};

const CENTER_Y_PERCENT = 55;

const parseAngle = (angle: number | string | null | undefined): number => {
  if (angle == null || (typeof angle === 'string' && angle.trim() === '')) {
    return NaN;
  }
  return Number(angle);
};

const getMaxDownwardFactor = (
  startAngle: number | string | null | undefined,
  endAngle: number | string | null | undefined,
): number => {
  const start = parseAngle(startAngle);
  const end = parseAngle(endAngle);
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    return 1;
  }
  // ECharts Gauge sweeps clockwise by default from startAngle down to effectiveEnd.
  const effectiveEnd =
    end <= start ? end : end - 360 * (Math.floor((end - start) / 360) + 1);
  const crossesBottom =
    Math.ceil((effectiveEnd - 270) / 360) <= Math.floor((start - 270) / 360);
  if (crossesBottom) {
    return 1;
  }
  return Math.max(
    0,
    -Math.sin((start * Math.PI) / 180),
    -Math.sin((end * Math.PI) / 180),
  );
};

const calculateAxisLineWidth = (
  data: DataRecord[],
  fontSize: number,
  overlap: boolean,
): number => (overlap ? fontSize : data.length * fontSize);

const calculateMin = (data: GaugeDataItemOption[]) =>
  2 * Math.min(...data.map(d => d.value as number).concat([0]));

const calculateMax = (data: GaugeDataItemOption[]) =>
  2 * Math.max(...data.map(d => d.value as number).concat([0]));

export default function transformProps(
  chartProps: EchartsGaugeChartProps,
): GaugeChartTransformedProps {
  const {
    width,
    height,
    formData,
    queriesData,
    hooks,
    filterState,
    theme,
    emitCrossFilters,
    datasource,
  } = chartProps;

  const gaugeSeriesOptions = defaultGaugeSeriesOption(theme);
  const {
    verboseMap = {},
    currencyFormats = {},
    columnFormats = {},
    currencyCodeColumn,
  } = datasource;
  const {
    groupby,
    metric,
    minVal,
    maxVal,
    minMetric,
    maxMetric,
    colorScheme,
    fontSize,
    numberFormat,
    currencyFormat,
    animation,
    showProgress,
    overlap,
    roundCap,
    showAxisLabel = true,
    showAxisTick,
    showSplitLine,
    splitNumber,
    startAngle,
    endAngle,
    showPointer,
    intervals,
    intervalColorIndices,
    intervalsRelative,
    intervalColors,
    valueFormatter,
    sliceId,
  }: EchartsGaugeFormData = { ...DEFAULT_GAUGE_FORM_DATA, ...formData };
  const refs: Refs = {};
  const data = (queriesData[0]?.data || []) as DataRecord[];
  const detectedCurrency = queriesData[0]?.detected_currency;
  const coltypeMapping = getColtypesMapping(queriesData[0]);
  const numberFormatter = getValueFormatter(
    metric,
    currencyFormats,
    columnFormats,
    numberFormat,
    currencyFormat,
    undefined,
    data,
    currencyCodeColumn,
    detectedCurrency,
  );
  const colorFn = CategoricalColorNamespace.getScale(colorScheme as string);
  const axisLineWidth = calculateAxisLineWidth(data, fontSize, overlap);
  const groupbyLabels = groupby.map(getColumnLabel);
  const formatValue = (value: number) =>
    valueFormatter.replace('{value}', numberFormatter(value));
  const axisTickLength = FONT_SIZE_MULTIPLIERS.axisTickLength * fontSize;
  const splitLineLength = FONT_SIZE_MULTIPLIERS.splitLineLength * fontSize;
  const titleOffsetFromTitle =
    FONT_SIZE_MULTIPLIERS.titleOffsetFromTitle * fontSize;
  const detailOffsetFromTitle =
    FONT_SIZE_MULTIPLIERS.detailOffsetFromTitle * fontSize;
  const columnsLabelMap = new Map<string, string[]>();
  const metricLabel = getMetricLabel(metric as QueryFormMetric);

  const transformedData: GaugeDataItemOption[] = data.map(
    (data_point, index) => {
      const name = groupbyLabels
        .map(column => `${verboseMap[column] || column}: ${data_point[column]}`)
        .join(', ');
      const colorLabel = groupbyLabels.map(col => data_point[col] as string);
      columnsLabelMap.set(
        name,
        groupbyLabels.map(col => data_point[col] as string),
      );
      let item: GaugeDataItemOption = {
        value: data_point[metricLabel] as number,
        name,
        itemStyle: {
          color: colorFn(colorLabel, sliceId),
        },
        title: {
          offsetCenter: [
            '0%',
            `${index * titleOffsetFromTitle + OFFSETS.titleFromCenter}%`,
          ],
          fontSize,
          color: theme.colorTextSecondary,
        },
        detail: {
          offsetCenter: [
            '0%',
            `${
              index * titleOffsetFromTitle +
              OFFSETS.titleFromCenter +
              detailOffsetFromTitle
            }%`,
          ],
          fontSize: FONT_SIZE_MULTIPLIERS.detailFontSize * fontSize,
          color: theme.colorText,
        },
      };
      if (
        filterState.selectedValues &&
        !filterState.selectedValues.includes(name)
      ) {
        item = {
          ...item,
          itemStyle: {
            color: colorFn(index, sliceId),
            opacity: OpacityEnum.SemiTransparent,
          },
          detail: {
            show: false,
          },
          title: {
            show: false,
          },
        };
      }
      return item;
    },
  );

  const { setDataMask = () => {}, onContextMenu } = hooks;

  // All gauges share one axis, so grouped rows collapse to the widest
  // bounds: the smallest min and the largest max across groups.
  const boundFromRows = (
    boundMetric: EchartsGaugeFormData['maxMetric'],
    pick: (...values: number[]) => number,
  ) => {
    const values = data
      .map(row => getMetricValue(row, boundMetric))
      .filter((value): value is number => value !== undefined);
    return values.length ? pick(...values) : undefined;
  };

  const min = resolveBound({
    fromMetric: boundFromRows(minMetric, Math.min),
    fixed: minVal,
    fallback: () => calculateMin(transformedData),
  });
  let max = resolveBound({
    fromMetric: boundFromRows(maxMetric, Math.max),
    fixed: maxVal,
    fallback: () => calculateMax(transformedData),
  });
  if ((minMetric || maxMetric) && max <= min) {
    // e.g. a target metric of 0; keep a usable axis instead of a blank gauge
    max = min + (Math.abs(min) || 1);
  }
  const axisLabels = range(min, max, (max - min) / splitNumber);
  const axisLabelLength = Math.max(
    ...axisLabels.map(label => numberFormatter(label).length).concat([1]),
  );
  const intervalBoundsAndColors = getIntervalBoundsAndColors(
    intervals,
    intervalColorIndices,
    intervalColors,
    colorFn,
    min,
    max,
    intervalsRelative,
  );
  const splitLineDistance =
    axisLineWidth + splitLineLength + OFFSETS.ticksFromLine;
  const axisLabelDistance =
    FONT_SIZE_MULTIPLIERS.axisLabelDistance *
      fontSize *
      FONT_SIZE_MULTIPLIERS.axisLabelLength *
      axisLabelLength +
    (showSplitLine ? splitLineLength : 0) +
    (showAxisTick ? axisTickLength : 0) +
    OFFSETS.ticksFromLine -
    axisLineWidth;
  const axisTickDistance =
    axisLineWidth + axisTickLength + OFFSETS.ticksFromLine;

  const progress = {
    show: showProgress,
    overlap,
    roundCap,
    width: fontSize,
  };
  const splitLine = {
    show: showSplitLine,
    distance: -splitLineDistance,
    length: splitLineLength,
    lineStyle: {
      width: FONT_SIZE_MULTIPLIERS.splitLineWidth * fontSize,
      color: gaugeSeriesOptions.splitLine?.lineStyle?.color,
    },
  };
  const axisLine = {
    roundCap,
    lineStyle: {
      width: axisLineWidth,
      color: gaugeSeriesOptions.axisLine?.lineStyle?.color,
    },
  };
  const isAxisLabelVisible = showAxisLabel !== false;
  const axisLabel = {
    show: isAxisLabelVisible,
    distance: -axisLabelDistance,
    fontSize,
    formatter: numberFormatter,
    color: gaugeSeriesOptions.axisLabel?.color,
  };
  const axisTick = {
    show: showAxisTick,
    distance: -axisTickDistance,
    length: axisTickLength,
    lineStyle: gaugeSeriesOptions.axisTick?.lineStyle as AxisTickLineStyle,
  };
  const detail = {
    valueAnimation: animation,
    formatter: (value: number) => formatValue(value),
    color: gaugeSeriesOptions.detail?.color,
  };
  const tooltip = {
    ...getDefaultTooltip(refs),
    formatter: (params: CallbackDataParams) => {
      const { name, value } = params;
      return tooltipHtml([[metricLabel, formatValue(value as number)]], name);
    },
  };

  let pointer;
  if (intervalBoundsAndColors.length) {
    splitLine.lineStyle.color =
      INTERVAL_GAUGE_SERIES_OPTION.splitLine?.lineStyle?.color;
    axisTick.lineStyle.color = INTERVAL_GAUGE_SERIES_OPTION?.axisTick?.lineStyle
      ?.color as string;
    axisLabel.color = INTERVAL_GAUGE_SERIES_OPTION.axisLabel?.color;
    axisLine.lineStyle.color = intervalBoundsAndColors;
    pointer = {
      show: showPointer,
      showAbove: false,
      itemStyle: INTERVAL_GAUGE_SERIES_OPTION.pointer?.itemStyle,
    };
  } else {
    pointer = {
      show: showPointer,
      showAbove: false,
    };
  }

  const halfMinDimension = Math.min(width, height) / 2;
  let radius: number;
  if (isAxisLabelVisible) {
    radius = halfMinDimension - axisLabelDistance - axisTickDistance;
  } else {
    // Only reserve radial margin for external axis decorations that remain visible.
    let outerMargin = OFFSETS.ticksFromLine;
    if (showSplitLine) {
      outerMargin += splitLineLength;
    } else if (showAxisTick) {
      outerMargin += axisTickLength;
    }
    const bottomClearance = height * ((100 - CENTER_Y_PERCENT) / 100);
    const maxDownwardFactor = getMaxDownwardFactor(startAngle, endAngle);
    const availableRadius =
      maxDownwardFactor > 0
        ? Math.min(halfMinDimension, bottomClearance / maxDownwardFactor)
        : halfMinDimension;
    radius = Math.max(0, availableRadius - outerMargin);
  }

  const series: GaugeSeriesOption[] = [
    {
      type: 'gauge',
      startAngle,
      endAngle,
      min,
      max,
      progress,
      animation,
      axisLine: axisLine as GaugeSeriesOption['axisLine'],
      splitLine,
      splitNumber,
      axisLabel,
      axisTick,
      pointer,
      detail,
      tooltip,
      radius,
      center: ['50%', `${CENTER_Y_PERCENT}%`],
      data: transformedData,
    },
  ];

  const echartOptions: EChartsCoreOption = {
    tooltip: {
      ...getDefaultTooltip(refs),
      trigger: 'item',
    },
    series,
  };

  return {
    formData,
    width,
    height,
    echartOptions,
    setDataMask,
    emitCrossFilters,
    labelMap: Object.fromEntries(columnsLabelMap),
    groupby,
    selectedValues: filterState.selectedValues || [],
    onContextMenu,
    refs,
    coltypeMapping,
  };
}
