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
/* eslint-disable camelcase */
import { invert, isEmpty } from 'lodash-es';
import { rebaseToPercentChange } from './percentChange';
import { t } from '@apache-superset/core/translation';
import {
  AnnotationLayer,
  AxisType,
  buildCustomFormatters,
  CategoricalColorNamespace,
  ComparisonType,
  CurrencyFormatter,
  DataRecordValue,
  DTTM_ALIAS,
  ensureIsArray,
  tooltipHtml,
  truncateLabel,
  getCustomFormatter,
  getMetricLabel,
  getNumberFormatter,
  getXAxisLabel,
  isDefined,
  isAdhocMetricSimple,
  isEventAnnotationLayer,
  isFormulaAnnotationLayer,
  isIntervalAnnotationLayer,
  isPhysicalColumn,
  isTimeseriesAnnotationLayer,
  isXAxisSet,
  LegendState,
  resolveAutoCurrency,
  TimeseriesChartDataResponseResult,
  TimeseriesDataRecord,
  NumberFormats,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { isThemeDark } from '@apache-superset/core/theme';
import {
  extractExtraMetrics,
  getOriginalSeries,
  getTimeOffset,
  isDerivedSeries,
  SortSeriesType,
} from '@superset-ui/chart-controls';
import type { EChartsCoreOption } from 'echarts/core';
import type {
  LineStyleOption,
  CallbackDataParams,
} from 'echarts/types/src/util/types';
import type { SeriesOption } from 'echarts';
import {
  EchartsTimeseriesChartProps,
  EchartsTimeseriesFormData,
  EchartsTimeseriesSeriesType,
  BarValueLabelPosition,
  OrientationType,
  TimeseriesCustomLegend,
  TimeseriesChartTransformedProps,
  TimeseriesLegendIcon,
  TimeseriesLegendItem,
  TimeseriesLegendLineType,
} from './types';
import { DEFAULT_FORM_DATA } from './constants';
import {
  ForecastSeriesEnum,
  ForecastValue,
  LegendOrientation,
  LegendType,
  Refs,
} from '../types';
import { parseAxisBound } from '../utils/controls';
import {
  boundaryLabelsFitUnderBars,
  calculateLowerLogTick,
  dedupSeries,
  extractDataTotalValues,
  extractSeries,
  extractShowValueIndexes,
  extractTooltipKeys,
  getAreaScaledSymbolSize,
  getAxisType,
  getColtypesMapping,
  getDerivedSeriesDashPattern,
  getDerivedSeriesPatternIndex,
  getHorizontalLegendAvailableWidth,
  getLegendProps,
  getLegendScrollDataIndex,
  getMinAndMaxFromBounds,
  getTemporalAxisTickConfig,
  measureTextWidth,
  resolveTemporalTickValues,
  XAxisSortSeries,
} from '../utils/series';
import { resolveLegendLayout } from '../utils/legendLayout';
import {
  extractAnnotationLabels,
  getAnnotationData,
} from '../utils/annotation';
import {
  collapseForecastKeys,
  extractForecastSeriesContext,
  extractForecastSeriesContexts,
  extractForecastValuesFromTooltipParams,
  formatForecastTooltipSeries,
  isConfidenceBandSeries,
  rebaseForecastDatum,
  reorderForecastSeries,
} from '../utils/forecast';
import { convertInteger } from '../utils/convertInteger';
import { defaultGrid, defaultLegendPadding, defaultYAxis } from '../defaults';
import {
  getBarsAverage,
  getBaselineSeriesForStream,
  getPadding,
  getTimeseriesLegendMaxWidth,
  getViableTimeseriesEchartOptions,
  transformAverageLine,
  transformEventAnnotation,
  transformFormulaAnnotation,
  transformIntervalAnnotation,
  transformSeries,
  transformTimeseriesAnnotation,
} from './transformers';
import {
  NULL_STRING,
  OpacityEnum,
  StackControlsValue,
  TIMEGRAIN_TO_TIMESTAMP,
  TIMESERIES_CONSTANTS,
} from '../constants';
import {
  createTooltipMetricSpecs,
  getTooltipMetricRows,
  hasNonZeroTooltipValue,
  type TooltipValues,
} from './tooltipMetricRows';
import { getDefaultTooltip, getTooltipOnlyMetrics } from '../utils/tooltip';
import {
  createDedupXAxisFormatter,
  createPaddedExtentFloorFormatter,
  createSpacedXAxisFormatter,
  getBoundaryTimeFormatter,
  getZoomLabelOptions,
  getPercentFormatter,
  getTooltipTimeFormatter,
  getXAxisDomain,
  getTimeAxisTitle,
  getXAxisFormatter,
  getYAxisFormatter,
  withTimezone,
} from '../utils/formatters';
import { getRepeatedHourAxis } from '../utils/repeatedHours';
import { safeParseEChartOptions } from '../utils/safeEChartOptionsParser';
import { mergeCustomEChartOptions } from '../utils/mergeCustomEChartOptions';

type LegendSeriesVisual = {
  itemStyle?: { color?: unknown; opacity?: unknown };
  lineStyle?: {
    color?: unknown;
    opacity?: unknown;
    type?: unknown;
    width?: unknown;
  };
  name?: string | number;
  symbol?: unknown;
  type?: string;
};

// ECharts draws a circle for `none` and falls back to the series default when unset.
function normalizeLegendSymbol(symbol: unknown, fallback: string): string {
  if (symbol === 'none') {
    return 'circle';
  }
  return typeof symbol === 'string' ? symbol : fallback;
}

// The icon inherits the series opacity, except that an invisible series
// (opacity 0) still gets a visible icon so the legend entry can be read.
function normalizeLegendOpacity(opacity: unknown): number {
  return typeof opacity === 'number' && opacity > 0 && opacity < 1
    ? opacity
    : 1;
}

// The symbol on a line icon takes itemStyle.opacity, as in ECharts. transformSeries
// sets it to 0 when rich tooltip and markers are both off, which hides the symbol.
function normalizeLegendSymbolOpacity(opacity: unknown): number {
  return typeof opacity === 'number' && opacity >= 0 && opacity <= 1
    ? opacity
    : 1;
}

/**
 * The icon the ECharts legend would draw for a series: its line in the series'
 * dash style with its symbol, the symbol alone for scatter, a box otherwise.
 * The legend line is 2px like ECharts' `lineStyle.width: 'auto'`, or hidden
 * when the series hides its own line.
 */
export function getLegendSeriesIcon(
  series: SeriesOption | undefined,
): TimeseriesLegendIcon {
  const visual = series as LegendSeriesVisual | undefined;
  if (visual?.type === 'scatter') {
    return {
      shape: 'symbol',
      opacity: normalizeLegendOpacity(visual.itemStyle?.opacity),
      symbol: normalizeLegendSymbol(visual.symbol, 'circle'),
    };
  }
  if (visual?.type !== 'line') {
    return {
      shape: 'box',
      opacity: normalizeLegendOpacity(visual?.itemStyle?.opacity),
    };
  }
  const { opacity, type, width } = visual.lineStyle ?? {};
  let lineType: TimeseriesLegendLineType = 'solid';
  if (type === 'dashed' || type === 'dotted') {
    lineType = type;
  } else if (typeof type === 'number') {
    lineType = [type];
  } else if (Array.isArray(type)) {
    lineType = type;
  }
  return {
    shape: 'line',
    lineType,
    lineWidth: width === 0 ? 0 : 2,
    opacity: normalizeLegendOpacity(opacity),
    symbol: normalizeLegendSymbol(visual.symbol, 'emptyCircle'),
    symbolOpacity: normalizeLegendSymbolOpacity(visual.itemStyle?.opacity),
  };
}

function getLegendSeriesColor(
  series: SeriesOption | undefined,
  fallbackColor: string,
): string {
  const visual = series as LegendSeriesVisual | undefined;
  const color = visual?.itemStyle?.color ?? visual?.lineStyle?.color;
  return typeof color === 'string' ? color : fallbackColor;
}

function buildTimeseriesCustomLegend({
  fallbackColor,
  grid,
  interactive,
  legendNames,
  legendState,
  orientation,
  series,
  showSelectors,
}: {
  fallbackColor: string;
  grid: TimeseriesCustomLegend['grid'];
  interactive: boolean;
  legendNames: string[];
  legendState?: LegendState;
  orientation: LegendOrientation;
  series: SeriesOption[];
  showSelectors: boolean;
}): TimeseriesCustomLegend {
  const firstSeriesByName = new Map<string, SeriesOption>();
  series.forEach(seriesOption => {
    const { name } = seriesOption as LegendSeriesVisual;
    if (name !== undefined && !firstSeriesByName.has(String(name))) {
      firstSeriesByName.set(String(name), seriesOption);
    }
  });

  const seen = new Set<string>();
  const items = legendNames.flatMap<TimeseriesLegendItem>(name => {
    if (seen.has(name)) {
      return [];
    }
    seen.add(name);

    const rowBreak = name === '' || name === '\n';
    const matchingSeries = firstSeriesByName.get(name);
    if (!rowBreak && !matchingSeries) {
      return [];
    }

    return [
      {
        color: getLegendSeriesColor(matchingSeries, fallbackColor),
        icon: getLegendSeriesIcon(matchingSeries),
        interactive: interactive && !rowBreak,
        name,
        selected: legendState?.[name] !== false,
      },
    ];
  });

  return {
    grid,
    items,
    orientation,
    showSelectors,
  };
}

const visibleSymbols = [
  'rect',
  'triangle',
  'diamond',
  'roundRect',
  'pin',
] as const;

/**
 * Parses a user supplied minimum axis interval into a positive number.
 * Returns undefined when the control is empty or not a valid number, so
 * ECharts falls back to its automatic tick calculation.
 */
function parseMinInterval(
  value: number | string | null | undefined,
): number | undefined {
  if (value === null || value === undefined || value === '') return undefined;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
}

/**
 * Given the fully-built ECharts series (each already carrying its resolved
 * `stack` id, see `getTimeCompareStackId`), find the largest per-index total
 * across all series sharing a stack, then return the largest such total
 * across all stacks. Series without a `stack` id (e.g. annotation layers)
 * are ignored since they aren't part of any stacked total.
 */
function getMaxStackedValueByStack(
  series: SeriesOption[],
  isHorizontal: boolean,
): number {
  const totalsByStack = new Map<string, number[]>();
  series.forEach(entry => {
    const rawStackId = (entry as { stack?: unknown }).stack;
    const stackId = typeof rawStackId === 'string' ? rawStackId : undefined;
    if (!stackId || !Array.isArray(entry.data)) return;
    const totals = totalsByStack.get(stackId) ?? [];
    (entry.data as unknown[]).forEach((datum, idx) => {
      let value: unknown = datum;
      if (Array.isArray(datum)) {
        value = isHorizontal ? datum[0] : datum[1];
      } else if (datum && typeof datum === 'object' && 'value' in datum) {
        const rawValue = (datum as { value: unknown }).value;
        if (Array.isArray(rawValue)) {
          value = isHorizontal ? rawValue[0] : rawValue[1];
        } else {
          value = rawValue;
        }
      }
      if (typeof value === 'number' && !Number.isNaN(value)) {
        totals[idx] = (totals[idx] ?? 0) + value;
      }
    });
    totalsByStack.set(stackId, totals);
  });
  let max = Number.NEGATIVE_INFINITY;
  totalsByStack.forEach(totals => {
    totals.forEach(value => {
      if (value > max) max = value;
    });
  });
  return max;
}

const INTEGER_LIKE = /^-?\d+$/;

// Diameter of the arrow drawn on a point clamped to a Y-axis bound.
const CLAMP_ARROW_SIZE = 14;

type NaturalSortMode = 'integer' | 'numeric' | 'lexicographic';

// Use one comparison mode per column to keep the sort transitive.
// See docs/decisions/echarts-category-axis-ordering.md.
function classifyNaturalSortMode(values: unknown[]): NaturalSortMode {
  let allInteger = true;
  let allNumeric = true;
  values.forEach(value => {
    if (value === undefined || value === null || value === '') return;
    const str = String(value);
    if (!INTEGER_LIKE.test(str)) {
      allInteger = false;
      if (!isFinite(Number(str))) {
        allNumeric = false;
      }
    }
  });
  if (allInteger) return 'integer';
  if (allNumeric) return 'numeric';
  return 'lexicographic';
}

function naturalCompare(a: any, b: any, mode: NaturalSortMode): number {
  const sa = a === undefined || a === null ? '' : String(a);
  const sb = b === undefined || b === null ? '' : String(b);

  if (sa === '' && sb === '') return 0;
  if (sa === '') return -1;
  if (sb === '') return 1;

  if (mode === 'integer') {
    const ba = BigInt(sa);
    const bb = BigInt(sb);
    if (ba < bb) return -1;
    if (ba > bb) return 1;
    return 0;
  }

  if (mode === 'numeric') {
    return Number(sa) - Number(sb);
  }

  return sa.localeCompare(sb);
}

export default function transformProps(
  chartProps: EchartsTimeseriesChartProps,
): TimeseriesChartTransformedProps {
  const {
    width,
    height,
    filterState,
    legendState,
    formData: { echartOptions: _echartOptions, ...formData },
    hooks,
    queriesData,
    datasource,
    theme,
    inContextMenu,
    emitCrossFilters,
    legendIndex,
  } = chartProps;

  let focusedSeries: string | null = null;

  const {
    verboseMap = {},
    columnFormats = {},
    currencyFormats = {},
    currencyCodeColumn,
  } = datasource;
  const [queryData] = queriesData;
  const xAxisColumn = getXAxisLabel(chartProps.rawFormData) as string;
  const repeatedHourAxis = getRepeatedHourAxis([queryData], xAxisColumn);
  const {
    data: queryRows = [],
    label_map = {},
    detected_currency: backendDetectedCurrency,
  } = queryData as TimeseriesChartDataResponseResult;

  const data = (repeatedHourAxis?.data[0] ?? queryRows) as typeof queryRows;
  const dataTypes = getColtypesMapping(queryData);
  const annotationData = getAnnotationData(chartProps);

  const {
    area,
    annotationLayers,
    colorScheme,
    connectNulls,
    contributionMode,
    forecastEnabled,
    groupby,
    legendOrientation,
    legendType,
    legendMargin,
    legendSort,
    logAxis,
    markerEnabled,
    markerSize,
    maxMarkerSize = 30,
    minMarkerSize = 5,
    metrics,
    minorSplitLine,
    minorTicks,
    gridlines,
    axisTicks,
    valueAxisLabels,
    onlyTotal,
    opacity,
    orientation,
    percentageThreshold,
    richTooltip,
    seriesType,
    showLegend,
    showSelectorLegend,
    showAverageLine,
    showValue,
    valueLabelPosition,
    size,
    labelPosition,
    colorByPrimaryAxis,
    sliceId,
    sortSeriesType,
    sortSeriesAscending,
    timeGrainSqla,
    forceMaxInterval,
    timeCompare,
    timeShiftColor,
    stack,
    tooltipTimeFormat,
    tooltipMetrics,
    tooltipSortByMetric,
    showTooltipTotal,
    showTooltipPercentage,
    tooltipTruncation,
    truncateXAxis,
    truncateYAxis,
    xAxis: xAxisOrig,
    xAxisBounds,
    xAxisForceCategorical,
    xAxisContinuousNumeric,
    xAxisLabelRotation,
    xAxisLabelInterval,
    xAxisSort,
    xAxisSortAsc,
    xAxisTimeFormat,
    xAxisNumberFormat,
    xAxisTitle: customXAxisTitle,
    xAxisTitleMargin: customXAxisTitleMargin,
    xAxisMinInterval,
    yAxisBounds,
    yAxisFormat,
    currencyFormat,
    yAxisMinInterval,
    yAxisTitle,
    yAxisTitleMargin,
    yAxisTitlePosition,
    zoomable,
    stackDimension,
  }: EchartsTimeseriesFormData = { ...DEFAULT_FORM_DATA, ...formData };
  const resolvedValueLabelPosition =
    valueLabelPosition ?? BarValueLabelPosition.OutsideEnd;

  const refs: Refs = {};
  const groupBy = ensureIsArray(groupby);
  // Series whose `label_map` entry led with a time offset, recorded before the shift
  // below drops it. That leading column is the only structural marker distinguishing a
  // derived comparison row from a base row whose dimension value happens to read like
  // the offset, and it is gone from `labelMap` by the time the formatters run.
  const derivedComparisonSeries = new Set<string>();
  // Metrics picked for the tooltip that aren't plotted. Their columns are
  // queried alongside the plotted metrics, but are only shown in the tooltip.
  // Raw labels are kept because they match the data's column names and the
  // keys of the tooltip value lookup.
  const tooltipOnlyMetrics = getTooltipOnlyMetrics({
    plottedMetrics: metrics,
    tooltipMetrics,
  });
  const tooltipOnlyMetricLabels = tooltipOnlyMetrics.map(getMetricLabel);
  // The `<metric>, <offset>` labels `renameOperator` generates when more than one
  // metric (displayed or sort-only) is pivoted with an actual-values comparison.
  const sortOnlyMetrics = extractExtraMetrics(chartProps.rawFormData);
  const allMetricLabels = new Set(
    [...ensureIsArray(metrics), ...sortOnlyMetrics].map(getMetricLabel),
  );
  // A `<metric>, <offset>` label equal to a metric's own label is never
  // generated: `renameOperator` leaves that comparison column unrenamed
  // (`<metric>__<offset>`, or `<type>__<metric>__<metric>__<offset>` for a
  // Difference/Percentage/Ratio comparison) rather than collide with it.
  const comparisonType = chartProps.rawFormData?.comparison_type;
  const metricOffsetLabels = new Set(
    [...allMetricLabels].flatMap(metricLabel =>
      ensureIsArray(timeCompare).map(offset => {
        const renamed = `${metricLabel}, ${offset}`;
        if (!allMetricLabels.has(renamed)) {
          return renamed;
        }
        const withOffset = `${metricLabel}__${offset}`;
        return comparisonType === ComparisonType.Values
          ? withOffset
          : `${comparisonType}__${metricLabel}__${withOffset}`;
      }),
    ),
  );
  // Each entry is copied before the offset is shifted off it: `label_map` is
  // part of the query response, which is transformed again on every re-render,
  // and a shifted entry would no longer be recognised as a comparison series.
  const labelMap: { [key: string]: string[] } = Object.entries(label_map)
    .map(([key, parts]): [string, string[]] => [key, [...parts]])
    .reduce((acc, entry) => {
      if (
        entry[1].length > groupBy.length &&
        Array.isArray(timeCompare) &&
        // a sort-only metric means more than one metric is pivoted, so the
        // offset never leads the entry; a leading offset-like part is then a
        // hidden metric that happens to share the offset's label
        sortOnlyMetrics.length === 0 &&
        timeCompare.includes(entry[1][0]) &&
        // a tooltip-only metric labelled like the offset keeps its own label:
        // `renameOperator` never renames a comparison column to a label that
        // collides with a metric's, so the entry is that metric's own column
        !tooltipOnlyMetricLabels.includes(entry[1][0])
      ) {
        derivedComparisonSeries.add(entry[0]);
        entry[1].shift();
      } else if (
        entry[1].length > groupBy.length &&
        Array.isArray(timeCompare) &&
        (metricOffsetLabels.has(entry[1][0]) ||
          // without dimensions the flat `<metric>, <offset>` label is split
          // into a tuple, so the whole label is the key
          (groupBy.length === 0 && metricOffsetLabels.has(entry[0])))
      ) {
        // `renameOperator` emits `<metric>, <offset>` as the leading part when more
        // than one metric is pivoted (including a hidden sort-only metric), so the
        // offset trails the metric instead of leading the entry.
        derivedComparisonSeries.add(entry[0]);
      }
      return { ...acc, [entry[0]]: entry[1] };
    }, {});
  const hasOwn = (obj: object, key: string) =>
    Object.prototype.hasOwnProperty.call(obj, key);
  // rebaseForecastDatum only renames a data column whose whole name has a
  // verboseMap entry, so a compound `<metric>, <dimensions>` (or
  // `<metric>, <offset>`) column keeps the raw metric label. The data keys
  // stay raw (the sort, totals and size lookups below depend on that); the
  // metric's verbose name is applied only to the rendered series name, the
  // way MixedTimeseries does. Longest labels first so a metric whose label
  // extends another's is matched as a whole.
  const displayedMetricLabels = ensureIsArray(metrics)
    .map(getMetricLabel)
    .sort((a, b) => b.length - a.length);
  const getCandidateDisplayName = (name: string): string => {
    const { name: baseName } = extractForecastSeriesContext(name);
    const parts = hasOwn(labelMap, baseName) ? labelMap[baseName] : undefined;
    // the tuple must carry a leading metric part; a plain dimension tuple
    // whose first value reads like a metric label is left alone
    if (!parts || parts.length <= groupBy.length) {
      return name;
    }
    const [leadingPart] = parts;
    const metricLabel = displayedMetricLabels.find(
      label =>
        name.startsWith(`${label}, `) &&
        (leadingPart === label ||
          // with dimensions and more than one pivoted metric, a comparison
          // series leads with the generated `<metric>, <offset>` label
          (metricOffsetLabels.has(leadingPart) &&
            leadingPart.startsWith(`${label}, `))),
    );
    if (metricLabel === undefined || !hasOwn(verboseMap, metricLabel)) {
      return name;
    }
    const verboseName = verboseMap[metricLabel];
    if (typeof verboseName !== 'string' || !verboseName) {
      return name;
    }
    return `${verboseName}${name.slice(metricLabel.length)}`;
  };
  const colorScale = CategoricalColorNamespace.getScale(colorScheme as string);
  const forecastRebasedData = rebaseForecastDatum(data, verboseMap);
  const timezone =
    repeatedHourAxis?.timezone ?? queryData.column_timezones?.[xAxisColumn];
  const { title: xAxisTitle, margin: xAxisTitleMargin } = getTimeAxisTitle(
    customXAxisTitle,
    customXAxisTitleMargin,
    repeatedHourAxis?.zoneTitle ?? timezone,
  );
  let xAxisLabel = xAxisColumn;
  if (
    isPhysicalColumn(chartProps.rawFormData?.x_axis) &&
    isDefined(verboseMap[xAxisLabel])
  ) {
    xAxisLabel = verboseMap[xAxisLabel];
  }
  // Restores the legacy nvd3 "Time-series Percent Change" view: every series
  // rebased client-side to its percent change from the first point. The
  // baseline can be re-indexed interactively via the draggable line the
  // chart component installs.
  const rebasePercentChange = Boolean(
    (formData as { rebasePercentChange?: boolean }).rebasePercentChange,
  );
  const isHorizontal = orientation === OrientationType.Horizontal;
  const rawXAxisDataType = dataTypes?.[xAxisLabel] ?? dataTypes?.[xAxisOrig];

  const resolvedTimeGrain =
    formData.extraFormData?.time_grain_sqla ?? timeGrainSqla;

  // Recover a temporal axis type using the query's axis selection rules.
  // See docs/decisions/echarts-category-axis-ordering.md.
  const rawXAxisDataTypeIsUsable = typeof rawXAxisDataType === 'number';
  const rawXAxisColumnName = isXAxisSet(chartProps.rawFormData)
    ? isPhysicalColumn(chartProps.rawFormData.x_axis)
      ? chartProps.rawFormData.x_axis
      : undefined
    : ((chartProps.rawFormData as { granularity_sqla?: string })
        ?.granularity_sqla ?? undefined);
  const xAxisDatasourceColumn = datasource.columns?.find(
    column => column.column_name === rawXAxisColumnName,
  );
  const isDesignatedTemporalColumn =
    !!xAxisDatasourceColumn?.is_dttm ||
    xAxisDatasourceColumn?.type_generic === GenericDataType.Temporal;
  const xAxisDataType =
    !rawXAxisDataTypeIsUsable && isDesignatedTemporalColumn
      ? GenericDataType.Temporal
      : rawXAxisDataType;
  // Bar series put a numeric x-axis on categories by default; the
  // `xAxisContinuousNumeric` opt-out keeps the continuous Value axis.
  const xAxisType = getAxisType(
    stack,
    xAxisForceCategorical,
    xAxisDataType,
    xAxisContinuousNumeric ? undefined : seriesType,
  );
  // Match sortOperator so the chart preserves an explicit backend sort.
  const xAxisSortAppliedByBackend =
    isDefined(xAxisSort) &&
    isDefined(xAxisSortAsc) &&
    isEmpty(groupBy) &&
    [
      xAxisColumn,
      ...ensureIsArray(metrics).map(getMetricLabel),
      ...extractExtraMetrics(chartProps.rawFormData).map(getMetricLabel),
    ].includes(xAxisSort);
  // Cumulative and rolling values depend on backend row order.
  const rollingType = (
    chartProps.rawFormData as { rolling_type?: string } | undefined
  )?.rolling_type;
  const hasOrderDependentPostProcessing =
    Boolean(rollingType) && rollingType !== 'None';
  // Preserve row order for series sorting and stacked-area gap filling.
  const hasSeriesNameSort =
    isDefined(xAxisSort) && (groupBy.length > 0 || metrics?.length > 1);
  // Sort the shared rows before building series or choosing the baseline.
  // See docs/decisions/echarts-category-axis-ordering.md.
  const shouldNaturalSort =
    xAxisType === AxisType.Category &&
    seriesType !== EchartsTimeseriesSeriesType.Bar &&
    !xAxisSortAppliedByBackend &&
    !hasOrderDependentPostProcessing &&
    !hasSeriesNameSort;
  const naturalSortMode = classifyNaturalSortMode(
    forecastRebasedData.map(row => row[xAxisLabel]),
  );
  const sortedForecastRebasedData = shouldNaturalSort
    ? [...forecastRebasedData].sort((row1, row2) =>
        naturalCompare(row1[xAxisLabel], row2[xAxisLabel], naturalSortMode),
      )
    : forecastRebasedData;
  const rebasedData = rebasePercentChange
    ? // the same temporal-alias fallback extractSeries applies, so a chart
      // with no explicit x-axis cannot have its x column rebased as data
      rebaseToPercentChange(sortedForecastRebasedData, xAxisLabel || DTTM_ALIAS)
    : sortedForecastRebasedData;
  // A rename must not land on a name another series already uses: the
  // display-name aliases (`dataKeyByDisplayName`, the `labelMap` handed to
  // cross-filters and drill-by) hold one data key per name, so two series
  // sharing a name would resolve to the same tuple. A series whose display
  // name is taken by a raw key or another rename keeps its raw name. The
  // decision is made per forecast base name, so a series and its forecast
  // columns are renamed together.
  const takenSeriesNames = new Set<string>(
    [...Object.keys(labelMap), ...Object.keys(rebasedData[0] ?? {})].map(
      key => extractForecastSeriesContext(key).name,
    ),
  );
  const displayNameByBaseName = new Map<string, string>();
  const getSeriesDisplayName = (name: string): string => {
    const { name: baseName } = extractForecastSeriesContext(name);
    let displayBaseName = displayNameByBaseName.get(baseName);
    if (displayBaseName === undefined) {
      const candidate = getCandidateDisplayName(baseName);
      displayBaseName =
        candidate !== baseName && takenSeriesNames.has(candidate)
          ? baseName
          : candidate;
      takenSeriesNames.add(displayBaseName);
      displayNameByBaseName.set(baseName, displayBaseName);
    }
    return displayBaseName === baseName
      ? name
      : `${displayBaseName}${name.slice(baseName.length)}`;
  };
  // Claim display names up front in sorted order, so when two series share a
  // candidate name, which one keeps it does not depend on the order the
  // series are first looked up in (query column order, value sort, legend
  // state). Only data columns take part: a label map key whose column
  // rebaseForecastDatum renamed never renders, so it must not take a name a
  // rendered series could use.
  Object.keys(rebasedData[0] ?? {})
    .sort()
    .forEach(name => getSeriesDisplayName(name));
  // `legendState` is keyed by the rendered series names, while the totals and
  // value-label helpers look series up by their data keys. Mirror the state of
  // each series renamed by getSeriesDisplayName onto its data key. A renamed
  // legend entry with no state of its own (the legend state was saved before
  // the metric had a verbose name) is drawn selected, so it counts as visible
  // rather than inheriting a stale entry under its raw name.
  let dataKeyLegendState: LegendState | undefined;
  if (legendState) {
    const translated: LegendState = Object.create(null);
    Object.keys(legendState).forEach(key => {
      translated[key] = legendState[key];
    });
    new Set([
      ...Object.keys(labelMap),
      ...Object.keys(rebasedData[0] ?? {}),
    ]).forEach(key => {
      const displayName = getSeriesDisplayName(key);
      if (displayName === key) {
        return;
      }
      if (hasOwn(legendState, displayName)) {
        translated[key] = legendState[displayName];
      } else if (
        extractForecastSeriesContext(displayName).type ===
        ForecastSeriesEnum.Observation
      ) {
        translated[key] = true;
      }
    });
    dataKeyLegendState = translated;
  }
  // With dimensions set, the pivot splits a metric into one
  // `<metric>, <dimension values>` column per series. `label_map` lists each
  // flattened column as `[metric, ...dimension values]`, so a metric's
  // columns are resolved through it rather than by matching on the column
  // name. A single-metric chart with `truncate_metric` drops the metric part
  // from its value columns, which is fine: only sort-only metrics need
  // resolving, and those always keep it.
  // `label_map` is built from the cached DataFrame's final columns, after
  // every post-processing operator (including Prophet) has run, so a
  // forecast's `<metric>, <dims>__yhat`/`__yhat_lower`/`__yhat_upper`
  // columns have the same `[metric, ...dims]` shape and would otherwise be
  // mistaken for one of the metric's own pivoted columns. Those are excluded
  // the same way they are hidden from the rendered series (see
  // extractForecastSeriesContext usage above), so the sort key never
  // depends on the forecast trend or confidence bounds.
  const pivotedColumnsOf = (
    metricLabel: string,
    { includeForecast = false }: { includeForecast?: boolean } = {},
  ): string[] =>
    Object.entries(labelMap)
      .filter(
        ([column, parts]) =>
          column !== metricLabel &&
          // without dimensions nothing is pivoted, and `label_map` maps a SQL
          // metric's label to its expression, which must not be mistaken for
          // a pivoted column of a sort-only metric with that expression
          groupBy.length > 0 &&
          // a metric-prefixed column carries the metric plus one part per
          // dimension; a truncated dimension tuple has no metric part and
          // must not be mistaken for one when a dimension value reads like
          // the metric label
          parts.length === groupBy.length + 1 &&
          parts[0] === metricLabel &&
          !derivedComparisonSeries.has(column) &&
          (includeForecast ||
            extractForecastSeriesContext(column).type ===
              ForecastSeriesEnum.Observation),
      )
      .map(([column]) => column);
  // rebasedData's keys have already been through rebaseForecastDatum, which
  // renames a key to its verboseMap entry when one is configured for that
  // metric. extraMetricLabels must be mapped the same way, or a sort-only
  // metric with a verbose_name set would silently fail to match here (and in
  // extractSeries below, which has the same requirement). The pivoted columns
  // keep their raw names (verbose mapping only applies to an exact metric
  // label), and must be excluded too so a sort-only metric is neither
  // rendered as series nor counted in stacked totals.
  // The scatter dot-size metric is also queried as an extra metric when it
  // doubles as the sort target; it must stay in the extracted series so the
  // size lookup can read it (it is hidden from rendering separately).
  const sizeMetricLabel =
    seriesType === EchartsTimeseriesSeriesType.Scatter && size
      ? getMetricLabel(size)
      : undefined;
  const extraMetrics = extractExtraMetrics(chartProps.rawFormData);
  const timeCompareOffsets = ensureIsArray(timeCompare).map(String);
  // Whether a data column holds values of the metric with the given raw
  // label: its own column (renamed to its verbose name when one is set, see
  // rebaseForecastDatum) or, with dimensions, a pivoted `<metric>, <dims>`
  // column; a time-shifted `<metric>__<offset>` column; or a forecast column
  // of any of those. With dimensions the column is resolved through
  // `label_map` so a displayed series whose dimension value reads like the
  // metric label is never mistaken for one of the metric's columns.
  const belongsToMetric = (column: string, rawLabel: string): boolean => {
    const { name } = extractForecastSeriesContext(column);
    const metricParts = [
      rawLabel,
      ...timeCompareOffsets.map(offset => `${rawLabel}__${offset}`),
    ];
    if (groupBy.length === 0) {
      return (
        name === (verboseMap[rawLabel] ?? rawLabel) ||
        metricParts.includes(name)
      );
    }
    const parts = labelMap[column];
    return (
      parts?.length === groupBy.length + 1 && metricParts.includes(parts[0])
    );
  };
  // Tooltip-only columns are never plotted: listing them with the hidden
  // sort-only columns keeps them out of the series, legend, stacking and
  // totals. A tooltip metric that also sizes scatter dots stays in the
  // extracted series, since the size lookup reads it from there.
  const tooltipOnlyColumns = (
    tooltipOnlyMetricLabels.length
      ? [...new Set(rebasedData.flatMap(row => Object.keys(row)))]
      : []
  ).filter(
    column =>
      column !== xAxisLabel &&
      tooltipOnlyMetricLabels.some(
        label => label !== sizeMetricLabel && belongsToMetric(column, label),
      ),
  );
  const extraMetricLabels = extraMetrics.map(getMetricLabel).flatMap(label =>
    label === sizeMetricLabel
      ? []
      : [
          // with dimensions the data is pivoted, so a sort-only metric has no
          // bare column of its own; a bare key whose label-map tuple is a
          // plain dimension tuple is a displayed series whose dimension value
          // happens to read like the metric label and must stay visible
          ...(groupBy.length > 0 &&
          labelMap[verboseMap[label] ?? label]?.length === groupBy.length
            ? []
            : [verboseMap[label] ?? label]),
          // forecast columns of a sort-only metric stay hidden too, even
          // though the sort key itself ignores them
          ...pivotedColumnsOf(label, { includeForecast: true }),
        ],
  );
  extraMetricLabels.push(...tooltipOnlyColumns);
  const { totalStackedValues, thresholdValues } = extractDataTotalValues(
    rebasedData,
    {
      stack,
      percentageThreshold,
      xAxisCol: xAxisLabel,
      legendState: dataKeyLegendState,
      extraMetricLabels,
    },
  );

  const isMultiSeries = groupBy.length || metrics?.length > 1;
  // `x_axis_sort` stores either a series aggregate (a `SortSeriesType`) or
  // the label of the x-axis column or of a metric. A single-series chart is
  // sorted by the backend sort operator; with several series the rows are
  // ordered here instead: by axis value, by an aggregate over every series,
  // or by the sum of the chosen metric's columns. The field is carried
  // through as-is, so a column or metric that happens to be named like an
  // aggregate is never guessed at.
  const sortSeriesTypes = new Set<string>(Object.values(SortSeriesType));
  const resolveXAxisSortSeries = (): XAxisSortSeries | undefined => {
    if (!isMultiSeries || typeof xAxisSort !== 'string') {
      return undefined;
    }
    if (sortSeriesTypes.has(xAxisSort)) {
      return xAxisSort as SortSeriesType;
    }
    if (
      xAxisSort === xAxisLabel ||
      xAxisSort === getXAxisLabel(chartProps.rawFormData)
    ) {
      return { axisValue: true };
    }
    const dataColumns = new Set(Object.keys(rebasedData[0] ?? {}));
    // `truncate_metric` drops the metric label from its own pivoted columns
    // when it is the sole displayed metric (see the comment on
    // `pivotedColumnsOf`), so that lookup finds nothing when a chart's only
    // metric is also the chosen sort target. With a single displayed metric,
    // every remaining series column is that metric's own pivoted value, so
    // fall back to summing them directly.
    const soleValueMetricLabel = isMultiSeries
      ? ensureIsArray(metrics).length === 1
        ? getMetricLabel(ensureIsArray(metrics)[0])
        : undefined
      : undefined;
    const isSoleValueMetricSort =
      isDefined(soleValueMetricLabel) &&
      (verboseMap[soleValueMetricLabel!] ?? soleValueMetricLabel) ===
        (verboseMap[xAxisSort] ?? xAxisSort);
    const truncatedMetricColumns =
      isSoleValueMetricSort && !pivotedColumnsOf(xAxisSort).length
        ? Object.keys(rebasedData[0] ?? {}).filter(
            column =>
              column !== xAxisLabel &&
              !extraMetricLabels.includes(column) &&
              // forecast trend and bounds never drive the sort key
              extractForecastSeriesContext(column).type ===
                ForecastSeriesEnum.Observation,
          )
        : [];
    const baseColumn = verboseMap[xAxisSort] ?? xAxisSort;
    // A Difference/Percentage/Ratio comparison drops the metric's own base
    // column (see the `compare` post-processing operator's
    // `drop_original_columns`) and replaces it with one
    // `<metric>, <offset>` column per configured offset (see
    // renameOperator), so when that metric is also the sort target, its
    // base column is gone from `dataColumns` and the renamed comparison
    // column(s) have to be summed instead. Guarded on the base column being
    // missing so an "actual values" comparison, which keeps it, is
    // unaffected. With dimensions, `label_map` (keyed by the raw metric
    // label) is consulted instead, see below.
    const comparisonColumnsOf = (metricLabel: string): string[] => {
      if (groupBy.length === 0) {
        return !dataColumns.has(metricLabel)
          ? ensureIsArray(timeCompare).map(
              offset => `${metricLabel}, ${offset}`,
            )
          : [];
      }
      // With dimensions and more than one pivoted metric, the comparison
      // columns read `<metric>, <offset>, <dims>`, so `label_map` leads them
      // with the `<metric>, <offset>` label. Only summed when the metric's own
      // pivoted columns were dropped by the comparison.
      if (pivotedColumnsOf(xAxisSort).length) {
        return [];
      }
      const offsetLabels = new Set(
        ensureIsArray(timeCompare).map(offset => `${xAxisSort}, ${offset}`),
      );
      return Object.entries(labelMap)
        .filter(
          ([column, parts]) =>
            parts.length === groupBy.length + 1 &&
            offsetLabels.has(parts[0]) &&
            extractForecastSeriesContext(column).type ===
              ForecastSeriesEnum.Observation,
        )
        .map(([column]) => column);
    };
    // With dimensions the metric has no bare column of its own, so a bare key
    // whose tuple is a plain dimension tuple is a displayed series whose
    // dimension value reads like the metric label; summing it in would let a
    // displayed value drive the sort.
    const baseColumnIsDimensionTuple =
      groupBy.length > 0 && labelMap[baseColumn]?.length === groupBy.length;
    const sumOfColumns = [
      ...(baseColumnIsDimensionTuple ? [] : [baseColumn]),
      ...pivotedColumnsOf(xAxisSort),
      ...truncatedMetricColumns,
      ...comparisonColumnsOf(baseColumn),
    ].filter(column => dataColumns.has(column));
    if (!sumOfColumns.length) {
      return undefined;
    }
    // The ungrouped MIN/MAX of a metric equals the MIN/MAX of its
    // per-dimension MIN/MAX values, the same way the ungrouped SUM equals
    // the sum of its per-dimension sums, so a simple MIN/MAX metric rolls
    // up the same way across the pivoted columns above. Other aggregates
    // (AVG, COUNT DISTINCT, ...) are not decomposable this way from
    // already-aggregated values and keep the Sum default (see
    // XAxisSortBySumOfColumns), a known limitation for those.
    const sortMetric = [...ensureIsArray(metrics), ...extraMetrics].find(
      candidate => getMetricLabel(candidate) === xAxisSort,
    );
    const aggregation =
      isAdhocMetricSimple(sortMetric) &&
      (sortMetric.aggregate === 'MIN' || sortMetric.aggregate === 'MAX')
        ? (SortSeriesType[
            sortMetric.aggregate === 'MIN' ? 'Min' : 'Max'
          ] as SortSeriesType)
        : undefined;
    return { sumOfColumns, ...(aggregation && { aggregation }) };
  };
  const xAxisSortSeries = resolveXAxisSortSeries();

  const fillStackedGaps = Boolean(stack) && !forecastEnabled;
  const extractSeriesOptions = {
    fillNeighborValue: fillStackedGaps ? 0 : undefined,
    xAxis: xAxisLabel,
    extraMetricLabels,
    stack,
    totalStackedValues,
    isHorizontal,
    sortSeriesType,
    sortSeriesAscending,
    xAxisSortSeries,
    xAxisSortSeriesAscending: isDefined(xAxisSortSeries)
      ? xAxisSortAsc
      : undefined,
    xAxisType,
  };
  const [allRawSeries, sortedTotalValues, minPositiveValue] = extractSeries(
    rebasedData,
    extractSeriesOptions,
  );
  // Stacking fills some missing values with 0, which would count as bars.
  const unfilledData =
    showAverageLine && stack
      ? new Map(
          extractSeries(rebasedData, {
            ...extractSeriesOptions,
            fillNeighborValue: undefined,
          })[0].map(({ name, data: values }) => [name, values]),
        )
      : undefined;
  // thresholdValues was computed from the pre-sort row order above; once
  // xAxisSortSeries reorders the rows (sortedTotalValues carries that same
  // permutation), a percentage-threshold label would otherwise be checked
  // against another category's stacked total. Rederive it from the already
  // correctly-permuted totals instead of re-sorting a second array in
  // lockstep.
  const sortedThresholdValues = isDefined(xAxisSortSeries)
    ? sortedTotalValues.map(
        total => ((percentageThreshold || 0) / 100) * (total ?? 0),
      )
    : thresholdValues;

  // Dot size by metric (scatter): the size metric's series are excluded from
  // rendering and instead provide per-point values that scale each marker's
  // area between minMarkerSize and maxMarkerSize.
  const sizeSeriesLabel = isDefined(sizeMetricLabel)
    ? (verboseMap[sizeMetricLabel!] ?? sizeMetricLabel)
    : undefined;
  const valueMetricLabels = ensureIsArray(metrics)
    .map(getMetricLabel)
    .map(label => verboseMap[label] ?? label);
  // When the size metric is also a value metric, the query dedupes them into a
  // single column, so each point's own value doubles as its size value.
  const sizeIsValueMetric = isDefined(sizeSeriesLabel)
    ? valueMetricLabels.includes(sizeSeriesLabel!)
    : false;
  // Verbose mapping only applies to a metric's exact base column (see
  // rebaseForecastDatum), so pivoted and time-comparison series keep the raw
  // metric label: a metric's series can be named `<verbose label>`,
  // `<raw label>, <dims>`, `<raw label>__<offset>` or
  // `<raw label>__<offset>, <dims>`. Given a raw metric label, return the
  // `<offset>|<dims>` key for a series name belonging to that metric, or
  // undefined if the name doesn't belong to it. Keying by offset pairs each
  // comparison value series with the size series and the tooltip-only values
  // from the same offset.
  const matchSeriesKey = (
    name: string,
    rawLabel: string,
  ): string | undefined => {
    const verboseLabel = verboseMap[rawLabel] ?? rawLabel;
    const candidates = [
      { label: verboseLabel, offset: '' },
      ...(verboseLabel !== rawLabel ? [{ label: rawLabel, offset: '' }] : []),
      ...timeCompareOffsets.map(offset => ({
        label: `${rawLabel}__${offset}`,
        offset,
      })),
    ];
    for (const { label, offset } of candidates) {
      if (name === label) {
        return `${offset}|`;
      }
      if (name.startsWith(`${label}, `)) {
        return `${offset}|${name.slice(label.length + 2)}`;
      }
    }
    return undefined;
  };
  const isSizeSeries = (name: string) =>
    isDefined(sizeMetricLabel) &&
    !sizeIsValueMetric &&
    matchSeriesKey(name, sizeMetricLabel!) !== undefined;
  const rawSeries = sizeSeriesLabel
    ? allRawSeries.filter(entry => !isSizeSeries(String(entry.name ?? '')))
    : allRawSeries;
  // A hidden size-only series carries its own value range (e.g. a revenue
  // metric driving dot size while a different metric renders on the value
  // axis), so recompute the lower bound used for log-axis ticks from the
  // series that actually render rather than the pre-filter allRawSeries.
  const renderedMinPositiveValue =
    rawSeries === allRawSeries
      ? minPositiveValue
      : rawSeries.reduce<number | undefined>((min, entry) => {
          (
            entry.data as [DataRecordValue, DataRecordValue][] | undefined
          )?.forEach(datum => {
            const value = isHorizontal ? datum[0] : datum[1];
            if (
              typeof value === 'number' &&
              value > 0 &&
              (min === undefined || value < min)
            ) {
              min = value;
            }
          });
          return min;
        }, undefined);
  // Maps each value series' dimension key to a lookup from primary-axis value
  // to size value.
  let sizeLookups: Map<string, Map<DataRecordValue, number>> | undefined;
  let sizeExtent: [number, number] | undefined;
  if (sizeSeriesLabel) {
    let sizeMin = Infinity;
    let sizeMax = -Infinity;
    if (sizeIsValueMetric) {
      rawSeries.forEach(entry => {
        (entry.data as DataRecordValue[][]).forEach(datum => {
          const sizeValue = isHorizontal ? datum[0] : datum[1];
          if (typeof sizeValue === 'number' && Number.isFinite(sizeValue)) {
            sizeMin = Math.min(sizeMin, sizeValue);
            sizeMax = Math.max(sizeMax, sizeValue);
          }
        });
      });
    } else {
      sizeLookups = new Map();
      allRawSeries
        .filter(entry => isSizeSeries(String(entry.name ?? '')))
        .forEach(entry => {
          const name = String(entry.name ?? '');
          const dimsKey = matchSeriesKey(name, sizeMetricLabel!)!;
          const lookup = new Map<DataRecordValue, number>();
          (entry.data as DataRecordValue[][]).forEach(datum => {
            const axisValue = isHorizontal ? datum[1] : datum[0];
            const sizeValue = isHorizontal ? datum[0] : datum[1];
            if (typeof sizeValue === 'number' && Number.isFinite(sizeValue)) {
              lookup.set(axisValue, sizeValue);
              sizeMin = Math.min(sizeMin, sizeValue);
              sizeMax = Math.max(sizeMax, sizeValue);
            }
          });
          sizeLookups!.set(dimsKey, lookup);
        });
    }
    if (sizeMin <= sizeMax) {
      sizeExtent = [sizeMin, sizeMax];
    }
  }
  // The dimension values of a series, read from its `label_map` tuple, whose
  // trailing parts are always the dimension values.
  const getSeriesDims = (name: string): string[] =>
    groupBy.length > 0 ? (labelMap[name] ?? []).slice(-groupBy.length) : [];
  // `renameOperator` renames a plotted metric's comparison series to
  // `<offset>[, <dims>]` when a single metric is plotted, and to
  // `<metric>, <offset>[, <dims>]` when several are, so neither carries the
  // `<metric>__<offset>` form matchSeriesKey reads. Return the offset of such
  // a renamed comparison series, or undefined for any other series. Only
  // series recorded in `derivedComparisonSeries` are considered, so a base
  // series whose dimension value reads like an offset is never mistaken for
  // one.
  const getRenamedComparisonOffset = (name: string): string | undefined => {
    if (!derivedComparisonSeries.has(name)) {
      return undefined;
    }
    const dims = getSeriesDims(name);
    const dimsSuffix = dims.length ? `, ${dims.join(', ')}` : '';
    const leading =
      dimsSuffix && name.endsWith(dimsSuffix)
        ? name.slice(0, -dimsSuffix.length)
        : name;
    // longest first, so an offset that ends another offset's label can't
    // shadow it
    return [...timeCompareOffsets]
      .sort((a, b) => b.length - a.length)
      .find(
        offset =>
          leading === offset ||
          leading.endsWith(`, ${offset}`) ||
          // a renamed label that would collide with a metric's own label keeps
          // the `<metric>__<offset>` column name instead
          leading.endsWith(`__${offset}`),
      );
  };
  // Strips the metric label off a series name, leaving the `<offset>|<dims>`
  // key used to match a value series with its size series and with the
  // tooltip-only values of the same dimensions and time offset.
  const rawValueMetricLabels = ensureIsArray(metrics).map(getMetricLabel);
  const getSeriesDimsKey = (name: string): string => {
    const renamedOffset = getRenamedComparisonOffset(name);
    if (renamedOffset !== undefined) {
      return `${renamedOffset}|${getSeriesDims(name).join(', ')}`;
    }
    for (const rawLabel of rawValueMetricLabels) {
      const key = matchSeriesKey(name, rawLabel);
      if (key !== undefined) {
        return key;
      }
    }
    return `|${name}`;
  };
  // A Difference, Percentage or Ratio comparison drops the base columns, so
  // its only plotted series is the derived one, which stands for the current
  // period compared with the prior one. Its tooltip rows show the tooltip
  // metric's current-period values, under the metric's plain label. A Values
  // comparison plots both periods, so each series keeps its own offset.
  const showsCurrentPeriodTooltip =
    timeCompareOffsets.length > 0 &&
    !!comparisonType &&
    comparisonType !== ComparisonType.Values;
  const getTooltipSeriesKey = (name: string): string => {
    const key = getSeriesDimsKey(name);
    return showsCurrentPeriodTooltip ? key.slice(key.indexOf('|')) : key;
  };
  // The original value of every tooltip-only metric, looked up by raw metric
  // label, then `<offset>|<dims>` series key (see getSeriesDimsKey), then
  // `String(<x-axis value>)`. Values are read before the percent-change
  // rebase, so the tooltip always shows the metric's own numbers. Forecast
  // trend and bounds are left out, and null and non-finite values are
  // skipped while zeros are kept.
  const tooltipXAxisColumn = xAxisLabel || DTTM_ALIAS;
  const tooltipColumnKeys = new Map<
    string,
    { label: string; seriesKey: string }
  >();
  new Set(
    tooltipOnlyMetricLabels.length
      ? forecastRebasedData.flatMap(row => Object.keys(row))
      : [],
  ).forEach(column => {
    if (
      column === tooltipXAxisColumn ||
      extractForecastSeriesContext(column).type !==
        ForecastSeriesEnum.Observation
    ) {
      return;
    }
    const label = tooltipOnlyMetricLabels.find(candidate =>
      belongsToMetric(column, candidate),
    );
    const seriesKey =
      label === undefined ? undefined : matchSeriesKey(column, label);
    if (label !== undefined && seriesKey !== undefined) {
      tooltipColumnKeys.set(column, { label, seriesKey });
    }
  });
  const tooltipValues: TooltipValues = new Map();
  (tooltipColumnKeys.size ? forecastRebasedData : []).forEach(row => {
    const rawXValue = row[tooltipXAxisColumn];
    // a null category is plotted as NULL_STRING (see extractSeries), so the
    // tooltip reports that as its axis value
    const xKey = String(
      rawXValue === null && xAxisType === AxisType.Category
        ? NULL_STRING
        : rawXValue,
    );
    tooltipColumnKeys.forEach(({ label, seriesKey }, column) => {
      const rawValue = row[column];
      const value = typeof rawValue === 'bigint' ? Number(rawValue) : rawValue;
      if (typeof value !== 'number' || !Number.isFinite(value)) {
        return;
      }
      if (!tooltipValues.has(label)) {
        tooltipValues.set(label, new Map());
      }
      const bySeries = tooltipValues.get(label)!;
      if (!bySeries.has(seriesKey)) {
        bySeries.set(seriesKey, new Map());
      }
      bySeries.get(seriesKey)!.set(xKey, value);
    });
  });
  // Normalize the configured dot size range so an inverted min/max still
  // scales larger metric values to larger dots.
  const markerSizeRange: [number, number] =
    minMarkerSize <= maxMarkerSize
      ? [minMarkerSize, maxMarkerSize]
      : [maxMarkerSize, minMarkerSize];

  // When stackDimension is configured, each series is assigned to a separate
  // ECharts stack group keyed by the dimension value. Compute this mapping
  // before calling extractShowValueIndexes so each group's topmost series is
  // tracked independently (fixing the bug where only the last series across
  // all groups was flagged to show the total label).
  // The label-map tuple is [metric, dim0, dim1, ...] when it carries a metric
  // (or offset) prefix and [dim0, dim1, ...] when the metric label was
  // truncated. The prefix length is derived per series below, so this index
  // is only the position of the stackDimension within the groupby list.
  const idxSelectedDimension =
    stack === StackControlsValue.Stack &&
    stackDimension &&
    chartProps.rawFormData?.groupby &&
    (chartProps.rawFormData.groupby as string[]).includes(stackDimension)
      ? (chartProps.rawFormData.groupby as string[]).indexOf(stackDimension)
      : -1;

  const seriesStackIds: string[] = rawSeries.map(entry => {
    if (idxSelectedDimension >= 0 && entry.id) {
      const parts = labelMap[entry.id];
      // a tuple carries a leading metric (or offset) part whenever it is
      // longer than the dimension list, which also covers comparison series
      // that keep their metric prefix for a single displayed metric
      const metricPartCount = Math.max(
        0,
        (parts?.length ?? 0) - groupBy.length,
      );
      const dimensionValue = parts?.[metricPartCount + idxSelectedDimension];
      if (dimensionValue !== undefined) {
        return String(dimensionValue);
      }
    }
    return '__default__';
  });

  // Compute per-stack-group totalStackedValues so each group's "onlyTotal"
  // label shows that group's own sum rather than the global sum across all
  // groups. Group series by their stack group key and sum their data.
  const perGroupTotalStackedValues: Record<string, number[]> =
    Object.create(null);
  if (stack && onlyTotal) {
    rawSeries.forEach((entry, idx) => {
      if (isConfidenceBandSeries(entry.name)) return;
      const group = seriesStackIds[idx];
      if (
        !Object.prototype.hasOwnProperty.call(perGroupTotalStackedValues, group)
      ) {
        perGroupTotalStackedValues[group] = [];
      }
      const groupTotals = perGroupTotalStackedValues[group];
      (entry.data as [any, number][] | undefined)?.forEach(
        (datum, dataIndex) => {
          if (entry.id && dataKeyLegendState && !dataKeyLegendState[entry.id])
            return;
          const val = isHorizontal ? datum[0] : datum[1];
          if (typeof val === 'number') {
            groupTotals[dataIndex] = (groupTotals[dataIndex] ?? 0) + val;
          }
        },
      );
    });
  }

  // The chart renders its series through reorderForecastSeries, so the
  // indexes must follow that order.
  const renderedRawSeries = reorderForecastSeries([
    ...rawSeries,
  ] as SeriesOption[]) as SeriesOption[];
  const showValueIndexes = extractShowValueIndexes(renderedRawSeries, {
    stack,
    onlyTotal,
    isHorizontal,
    legendState: dataKeyLegendState,
    seriesStackIds: renderedRawSeries.map(
      entry => seriesStackIds[rawSeries.indexOf(entry)],
    ),
  });
  const seriesContexts = extractForecastSeriesContexts(
    rawSeries.map(series => getSeriesDisplayName(String(series.name ?? ''))),
  );
  const isAreaExpand = stack === StackControlsValue.Expand;
  const series: SeriesOption[] = [];

  const forcePercentFormatter = Boolean(
    contributionMode || isAreaExpand || rebasePercentChange,
  );
  const percentFormatter = forcePercentFormatter
    ? getPercentFormatter(yAxisFormat)
    : getPercentFormatter(NumberFormats.PERCENT_2_POINT);

  // Resolve currency for AUTO mode (backend detection takes precedence)
  const resolvedCurrency = resolveAutoCurrency(
    currencyFormat,
    backendDetectedCurrency,
    data,
    currencyCodeColumn,
  );

  const defaultFormatter = resolvedCurrency?.symbol
    ? new CurrencyFormatter({
        d3Format: yAxisFormat,
        currency: resolvedCurrency,
      })
    : getNumberFormatter(yAxisFormat);
  const customFormatters = buildCustomFormatters(
    metrics,
    currencyFormats,
    columnFormats,
    yAxisFormat,
    resolvedCurrency,
    data,
    currencyCodeColumn,
  );
  // Display label and formatter of each tooltip-only metric, built once since
  // the tooltip formatter runs on every mousemove. Each metric keeps its own
  // format, even when the plotted values are shown as percentages.
  const tooltipMetricSpecs = createTooltipMetricSpecs({
    tooltipMetrics: tooltipOnlyMetrics,
    verboseMap,
    columnFormats,
    currencyFormats,
    tooltipTruncation,
    backendDetectedCurrency,
    data,
    currencyCodeColumn,
  });

  const array = ensureIsArray(chartProps.rawFormData?.time_compare);
  const inverted = invert(verboseMap);

  // A Percentage or Ratio time comparison replaces the derived series' values with a
  // dimensionless number, so that row is no longer in the source metric's units and
  // must not inherit its currency/D3 format.
  //
  // `label_map` carries the structured identity behind a rendered series name, and
  // `renameOperator` puts the offset at the front of a derived row's entry:
  //
  //   derived  '1 week ago, East'  -> ['1 week ago', 'East']
  //   derived  'count, 1 year ago' -> ['1 year ago', 'count']
  //   base     'sum__num, East'    -> ['sum__num', 'East']
  //
  // so the leading column says which it is. Matching the rendered name instead would
  // misread a base series whose dimension value happens to equal the offset — a region
  // literally named "1 week ago" gives 'sum__num, 1 week ago', which reads as derived.
  const isDerivedComparisonSeries = (seriesKey: string) => {
    // Recorded above, before the offset was shifted off the `label_map` entry.
    if (derivedComparisonSeries.has(seriesKey)) {
      return true;
    }
    const columns = labelMap?.[seriesKey];
    // The shift only runs when `timeCompare` is populated; otherwise the entry still
    // leads with the offset and can be read directly.
    return columns?.length
      ? columns.length > groupBy.length && array.includes(columns[0])
      : array.includes(seriesKey);
  };

  // Percentage yields `(s - c) / c`, which reads as a percentage. Ratio yields `s / c`,
  // a plain multiplier, so it takes a unitless number format rather than a percent one.
  const ratioFormatter = getNumberFormatter(NumberFormats.SMART_NUMBER);

  const getComparisonFormatter = (seriesKey: string) => {
    if (!isDerivedComparisonSeries(seriesKey)) {
      return undefined;
    }
    switch (chartProps.rawFormData?.comparison_type) {
      case ComparisonType.Percentage:
        return percentFormatter;
      case ComparisonType.Ratio:
        return ratioFormatter;
      default:
        return undefined;
    }
  };

  // With the "full range" time-shift option, offset series are outer-joined onto
  // the main series, which inserts null rows into the main series wherever the
  // comparison period has data the current period lacks. Connect nulls so the
  // main line stays continuous (matching the default left-join appearance) rather
  // than fragmenting at every inserted gap.
  const timeCompareFullRange = Boolean(
    chartProps.rawFormData?.time_compare_full_range,
  );

  const offsetLineWidths: { [key: string]: number } = {};

  // For horizontal bar charts, calculate min/max from data to avoid cutting off labels
  const shouldCalculateDataBounds =
    isHorizontal &&
    seriesType === EchartsTimeseriesSeriesType.Bar &&
    truncateYAxis;
  let dataMax: number | undefined;
  let dataMin: number | undefined;

  // Rendered series name -> data key, for the series getSeriesDisplayName
  // renames. Formatters, comparison lookups and `labelMap` stay keyed by the
  // data key.
  const dataKeyByDisplayName = new Map<string, string>();
  const averagedBars: { key: string; data: SeriesOption['data'] }[] = [];
  rawSeries.forEach((entry, seriesIdx) => {
    const entryName = String(entry.name || '');
    const seriesName = inverted[entryName] || entryName;
    const displayName = getSeriesDisplayName(entryName);
    if (displayName !== entryName) {
      dataKeyByDisplayName.set(displayName, entryName);
    }
    // isDerivedSeries checks for time comparison series patterns:
    // - "metric__1 day ago" pattern (via hasTimeOffset)
    // - "1 day ago, groupby" pattern (via hasTimeOffset)
    // - exact match "1 day ago" (via seriesName parameter)
    const derivedSeries = isDerivedSeries(
      entry,
      chartProps.rawFormData,
      seriesName,
    );

    const lineStyle: LineStyleOption = {};
    let lineSymbol;
    if (derivedSeries && timeShiftColor) {
      // Get the time offset for this series to assign different dash patterns
      const offset = getTimeOffset(entry, array) || seriesName;
      const patternIndex = getDerivedSeriesPatternIndex(
        offsetLineWidths,
        offset,
      );
      lineStyle.type = getDerivedSeriesDashPattern(patternIndex);

      lineStyle.opacity = OpacityEnum.DerivedSeries;
      lineSymbol = visibleSymbols[patternIndex % visibleSymbols.length];
    }

    // Calculate min/max from data for horizontal bar charts
    if (shouldCalculateDataBounds && entry.data && Array.isArray(entry.data)) {
      (entry.data as [number, any][]).forEach((datum: [number, any]) => {
        const [value] = datum;
        if (typeof value === 'number' && !Number.isNaN(value)) {
          if (dataMax === undefined || value > dataMax) {
            dataMax = value;
          }
          if (dataMin === undefined || value < dataMin) {
            dataMin = value;
          }
        }
      });
    }

    let colorScaleKey = getOriginalSeries(seriesName, array);

    // When there's a single metric with dimensions, the backend replaces the metric
    // with the time offset in derived series (e.g., "28 days ago, Medium" instead of
    // "SUM(sales), 28 days ago, Medium"). To match colors, strip the metric label
    // from original series so both produce the same key (e.g., "Medium").
    if (
      groupby &&
      groupby.length > 0 &&
      array.length > 0 &&
      metrics?.length === 1
    ) {
      const metricLabel = getMetricLabel(metrics[0]);
      colorScaleKey = colorScaleKey.replace(`${metricLabel}, `, '');
    }

    // If series name exactly matches a time offset (single metric case, no dimensions),
    // find the original series for color matching
    if (derivedSeries && array.includes(seriesName)) {
      const originalSeries = rawSeries.find(
        s =>
          !isDerivedSeries(
            s,
            chartProps.rawFormData,
            inverted[String(s.name || '')] || String(s.name || ''),
          ),
      );
      if (originalSeries) {
        const originalSeriesName =
          inverted[String(originalSeries.name || '')] ||
          String(originalSeries.name || '');
        colorScaleKey = getOriginalSeries(originalSeriesName, array);
      }
    }

    let symbolSizeFn:
      | ((value: (number | string | null)[]) => number)
      | undefined;
    if (sizeExtent) {
      const extent = sizeExtent;
      const sizeLookup = sizeLookups?.get(getSeriesDimsKey(entryName));
      if (sizeIsValueMetric || sizeLookup) {
        symbolSizeFn = value => {
          const sizeValue = sizeIsValueMetric
            ? value[isHorizontal ? 0 : 1]
            : sizeLookup!.get(value[isHorizontal ? 1 : 0]);
          // Points with a missing/invalid size value get the smallest
          // configured dot size; the fixed marker size control is hidden
          // when a size metric is set, so its value would be stale here.
          return typeof sizeValue === 'number'
            ? getAreaScaledSymbolSize(sizeValue, extent, markerSizeRange)
            : markerSizeRange[0];
        };
      }
    }

    const transformedSeries = transformSeries(
      displayName === entryName
        ? entry
        : { ...entry, id: displayName, name: displayName },
      colorScale,
      colorScaleKey,
      {
        area,
        connectNulls: Boolean(
          (connectNulls && !fillStackedGaps) ||
          derivedSeries ||
          timeCompareFullRange,
        ),
        filterState,
        seriesContexts,
        markerEnabled,
        markerSize,
        symbolSizeFn,
        areaOpacity: opacity,
        seriesType,
        legendState,
        stack,
        formatter: forcePercentFormatter
          ? percentFormatter
          : (getCustomFormatter(
              customFormatters,
              metrics,
              labelMap?.[seriesName]?.[0],
            ) ?? defaultFormatter),
        showValue: Boolean(showValue),
        valueLabelPosition: resolvedValueLabelPosition,
        onlyTotal,
        totalStackedValues:
          onlyTotal && Object.keys(perGroupTotalStackedValues).length > 0
            ? perGroupTotalStackedValues
            : sortedTotalValues,
        showValueIndexes,
        stackGroup: seriesStackIds[seriesIdx],
        thresholdValues: sortedThresholdValues,
        richTooltip,
        sliceId,
        isHorizontal,
        lineStyle,
        lineSymbol,
        timeCompare: array,
        timeShiftColor,
        // color by the data key, so label colors saved under the raw series
        // name (dashboard label_colors, shared label colors) still match a
        // series renamed by its metric's verbose name
        seriesKey: extractForecastSeriesContext(entryName).name,
        theme,
        hasDimensions: (groupBy?.length ?? 0) > 0,
        colorByPrimaryAxis,
        labelPosition,
      },
    );
    const isShiftedComparisonBar =
      comparisonType === ComparisonType.Values &&
      (hasOwn(labelMap, entryName)
        ? isDerivedComparisonSeries(entryName)
        : derivedSeries);
    // with a forecast the bars are predictions, not the data
    if (
      showAverageLine &&
      !forecastEnabled &&
      transformedSeries?.type === 'bar' &&
      !isShiftedComparisonBar &&
      legendState?.[displayName] !== false
    ) {
      // each time offset is stacked on its own unless a dimension splits the stack
      const stackId =
        idxSelectedDimension >= 0
          ? seriesStackIds[seriesIdx]
          : String(transformedSeries.stack);
      averagedBars.push({
        key: stack ? stackId : entryName,
        data: unfilledData?.get(entry.name) ?? entry.data,
      });
    }
    if (transformedSeries) {
      if (stack === StackControlsValue.Stream) {
        // bug in Echarts - `stackStrategy: 'all'` doesn't work with nulls, so we cast them to 0
        series.push({
          ...transformedSeries,
          data: (transformedSeries.data as any).map(
            (row: [string | number, number]) => [row[0], row[1] ?? 0],
          ),
        });
      } else {
        series.push(transformedSeries);
      }
    }
  });

  // Add x-axis color legend when colorByPrimaryAxis is enabled
  if (colorByPrimaryAxis && groupBy.length === 0 && series.length > 0) {
    // Hide original series from legend
    series.forEach(s => {
      s.legendHoverLink = false;
    });

    // Get x-axis values from the first series
    const [firstSeries] = series;
    if (firstSeries && Array.isArray(firstSeries.data)) {
      const xAxisValues: (string | number)[] = [];

      // Extract primary axis values (category axis)
      // For horizontal charts the category is at index 1, for vertical at index 0
      const primaryAxisIndex = isHorizontal ? 1 : 0;
      (firstSeries.data as any[]).forEach(point => {
        let xValue;
        if (point && typeof point === 'object' && 'value' in point) {
          const val = point.value;
          xValue = Array.isArray(val) ? val[primaryAxisIndex] : val;
        } else if (Array.isArray(point)) {
          xValue = point[primaryAxisIndex];
        } else {
          xValue = point;
        }
        xAxisValues.push(xValue);
      });

      // Create hidden series for legend (using 'line' type to not affect bar width)
      // Deduplicate x-axis values to avoid duplicate legend entries and unnecessary series
      const uniqueXAxisValues = Array.from(
        new Set(xAxisValues.map(v => String(v))),
      );
      uniqueXAxisValues.forEach(xValue => {
        const colorKey = xValue;
        series.push({
          name: xValue,
          type: 'line', // Use line type to not affect bar positioning
          data: [], // Empty - doesn't render
          itemStyle: {
            color: colorScale(colorKey, sliceId),
          },
          lineStyle: {
            color: colorScale(colorKey, sliceId),
          },
          silent: true,
          legendHoverLink: false,
          showSymbol: false,
        });
      });
    }
  }

  if (stack === StackControlsValue.Stream) {
    const baselineSeries = getBaselineSeriesForStream(
      series.map(entry => entry.data) as [string | number, number][][],
      seriesType,
    );

    series.unshift(baselineSeries);
  }

  // Snapshot the observation-series count before annotation layers are
  // appended below. Annotation series (formula/interval/event/timeseries)
  // carry their own configured values, which the Y axis clamp further
  // below must not rewrite, or an annotation could be moved to a location
  // that doesn't match its configuration.
  const observationSeriesCount = series.length;

  const selectedValues = (filterState.selectedValues || []).reduce(
    (acc: Record<string, number>, selectedValue: string) => {
      const index = series.findIndex(({ name }) => name === selectedValue);
      return {
        ...acc,
        [index]: selectedValue,
      };
    },
    {},
  );

  const average = getBarsAverage(averagedBars, isHorizontal);
  // a logarithmic axis has no position for zero or negative values
  const hasAverageLine = average !== undefined && !(logAxis && average <= 0);
  // small charts draw the line without its label, so it needs no room there
  const isAverageLabelVisible =
    hasAverageLine && height > TIMESERIES_CONSTANTS.compactChartHeight;
  // beside the plot the label does not cover the value of the last bar
  const isAverageLabelBesidePlot =
    isAverageLabelVisible && Boolean(showValue) && !isHorizontal;
  let averageLabelLines: string[] = [];
  if (hasAverageLine) {
    const averageFormatter = forcePercentFormatter
      ? percentFormatter
      : (rawSeries
          .map(({ name }) => getComparisonFormatter(String(name)))
          .find(Boolean) ??
        getCustomFormatter(customFormatters, metrics) ??
        getYAxisFormatter(
          metrics,
          forcePercentFormatter,
          customFormatters,
          defaultFormatter,
          yAxisFormat,
        ));
    averageLabelLines = [`${t('Average')}:`, averageFormatter(average)];
    series.push(
      transformAverageLine(average, isHorizontal, theme, {
        text: averageLabelLines.join(isAverageLabelBesidePlot ? '\n' : ' '),
        show: isAverageLabelVisible,
        isBesidePlot: isAverageLabelBesidePlot,
      }),
    );
  }

  annotationLayers
    .filter((layer: AnnotationLayer) => layer.show)
    .forEach((layer: AnnotationLayer) => {
      if (isFormulaAnnotationLayer(layer))
        series.push(
          transformFormulaAnnotation(
            layer,
            rebasedData as TimeseriesDataRecord[],
            xAxisLabel,
            xAxisType,
            colorScale,
            sliceId,
            orientation,
          ),
        );
      else if (isIntervalAnnotationLayer(layer)) {
        series.push(
          ...transformIntervalAnnotation(
            layer,
            data,
            annotationData,
            colorScale,
            theme,
            sliceId,
            orientation,
          ),
        );
      } else if (isEventAnnotationLayer(layer)) {
        series.push(
          ...transformEventAnnotation(
            layer,
            data,
            annotationData,
            colorScale,
            theme,
            sliceId,
            orientation,
          ),
        );
      } else if (isTimeseriesAnnotationLayer(layer)) {
        series.push(
          ...transformTimeseriesAnnotation(
            layer,
            markerSize,
            data,
            annotationData,
            colorScale,
            sliceId,
            orientation,
          ),
        );
      }
    });

  if (
    stack === StackControlsValue.Stack &&
    stackDimension &&
    chartProps.rawFormData.groupby
  ) {
    for (const s of series) {
      if (s.id && idxSelectedDimension >= 0) {
        const seriesId = String(s.id);
        const columnsArr =
          labelMap[dataKeyByDisplayName.get(seriesId) ?? seriesId];
        const metricPartCount = Math.max(
          0,
          (columnsArr?.length ?? 0) - groupBy.length,
        );
        const dimensionValue =
          columnsArr?.[metricPartCount + idxSelectedDimension];
        if (dimensionValue !== undefined) {
          (s as any).stack = dimensionValue;
        }
      }
    }
  }

  // axis bounds need to be parsed to replace incompatible values with undefined
  const [xAxisMin, xAxisMax] = (xAxisBounds || []).map(parseAxisBound);
  let [yAxisMin, yAxisMax] = (yAxisBounds || []).map(parseAxisBound);

  // default to 0-100% range when doing row-level contribution chart
  if ((contributionMode === 'row' || isAreaExpand) && stack) {
    if (yAxisMin === undefined) yAxisMin = 0;
    if (yAxisMax === undefined) {
      if (contributionMode === 'row') {
        // Contribution percentages are normalized so each stacked row should
        // sum to 1, but floating point rounding can push the actual stacked
        // total fractionally above 1 (e.g. 1.0000000000000002). Hard-capping
        // the axis max at exactly 1 in that case causes echarts to clip the
        // topmost stacked segment entirely rather than just rounding the
        // pixel width, which is most visible in horizontal orientation where
        // this axis is swapped onto the x-axis. Pad the max up to the actual
        // stacked total when it exceeds 1 so no segment gets clipped.
        //
        // This padding only applies in row-contribution mode: for an Expand
        // ("100% stacked") chart, `sortedTotalValues` holds the raw,
        // pre-normalization row totals (e.g. 100), not values near 1, so
        // padding against them here would stretch the axis out to the raw
        // total instead of the intended 0-1 range.
        //
        // `sortedTotalValues` sums every series value per row regardless of
        // which ECharts stack it belongs to, but with time_compare each
        // comparison period is its own independently-normalized stack (see
        // getTimeCompareStackId), so a chart with N comparison periods would
        // sum to ~N instead of ~1. Compute the max per stack instead, using
        // the already-built series (which carry the resolved stack ids).
        const stackedTotalMax = getMaxStackedValueByStack(series, isHorizontal);
        yAxisMax =
          Number.isFinite(stackedTotalMax) && stackedTotalMax > 1
            ? stackedTotalMax
            : 1;
      } else {
        yAxisMax = 1;
      }
    }
  } else if (
    logAxis &&
    yAxisMin === undefined &&
    renderedMinPositiveValue !== undefined
  ) {
    yAxisMin = calculateLowerLogTick(renderedMinPositiveValue);
  }

  // For horizontal bar charts, set max/min from calculated data bounds
  if (shouldCalculateDataBounds) {
    // For stacked charts, clamp against the per-row stacked total to avoid
    // clipping bars. Also keep dataMax so that mixed-sign stacks (where
    // positive and negative values cancel in the algebraic row sum) cannot
    // produce an axis max smaller than the largest individual positive segment.
    const stackedTotalMax = Math.max(
      ...sortedTotalValues.filter(
        (v): v is number => typeof v === 'number' && !Number.isNaN(v),
      ),
    );
    const effectiveDataMax = stack
      ? Math.max(dataMax ?? Number.NEGATIVE_INFINITY, stackedTotalMax)
      : dataMax;
    if (
      effectiveDataMax !== undefined &&
      Number.isFinite(effectiveDataMax) &&
      yAxisMax === undefined
    ) {
      yAxisMax = effectiveDataMax;
    }
    // Set min to actual data min for diverging bars
    if (dataMin !== undefined && yAxisMin === undefined && dataMin < 0) {
      yAxisMin = dataMin;
    }
  }

  // Whenever a Y axis bound is defined, whether explicitly configured or
  // derived above from the data, clamp series values to those bounds
  // instead of leaving raw out-of-range values in place. ECharts axis
  // clipping can otherwise drop an out-of-bounds point (and the line
  // segments around it) entirely rather than truncating it at the
  // boundary (see https://github.com/apache/superset/issues/27449).
  // The plotted coordinate is the clamped number. When that number
  // differs from the source value, `originalValue` keeps the source so
  // labels and tooltips do not report the bound as if it were the data
  // (see https://github.com/apache/superset/issues/45475).
  if (yAxisMin !== undefined || yAxisMax !== undefined) {
    const valueIndex = isHorizontal ? 0 : 1;
    type AxisValue = string | number | null | undefined;
    type AxisPoint = AxisValue[];
    const clampAxisValue = (value: AxisValue): AxisValue => {
      if (typeof value !== 'number' || Number.isNaN(value)) return value;
      let clamped = value;
      if (yAxisMin !== undefined) clamped = Math.max(clamped, yAxisMin);
      if (yAxisMax !== undefined) clamped = Math.min(clamped, yAxisMax);
      return clamped;
    };
    const clampPoint = (point: AxisPoint): AxisPoint => {
      const newPoint = [...point];
      newPoint[valueIndex] = clampAxisValue(newPoint[valueIndex]);
      return newPoint;
    };
    const withOriginalValue = (
      point: AxisPoint | Record<string, unknown>,
      source: AxisPoint,
      clampedPoint: AxisPoint,
    ): AxisPoint | Record<string, unknown> => {
      const original = source[valueIndex];
      const clamped = clampedPoint[valueIndex];
      const changed =
        typeof original === 'number' &&
        typeof clamped === 'number' &&
        original !== clamped;
      if (!changed) {
        return Array.isArray(point)
          ? clampedPoint
          : { ...point, value: clampedPoint };
      }
      return Array.isArray(point)
        ? { value: clampedPoint, originalValue: original }
        : { ...point, value: clampedPoint, originalValue: original };
    };
    // ECharts reads a numeric coord on a category axis as the category's
    // index, so arrows need the index, in order of first appearance.
    const categoryPos = isHorizontal ? 1 : 0;
    const categoryIndex = new Map<AxisValue, number>();
    if (xAxisType === AxisType.Category) {
      series.slice(0, observationSeriesCount).forEach(s => {
        if (!Array.isArray(s.data)) return;
        (s.data as (AxisPoint | { value?: AxisPoint })[]).forEach(point => {
          const tuple = Array.isArray(point) ? point : point?.value;
          const category = tuple?.[categoryPos];
          if (!categoryIndex.has(category)) {
            categoryIndex.set(category, categoryIndex.size);
          }
        });
      });
    }
    series.forEach((s, index) => {
      // Skip annotation series appended above; only clamp the chart's own
      // observation/legend/baseline series.
      if (index >= observationSeriesCount) return;
      if (!Array.isArray(s.data)) return;
      const clampedData = (
        s.data as (AxisPoint | Record<string, unknown>)[]
      ).map(point => {
        if (Array.isArray(point)) {
          return withOriginalValue(point, point, clampPoint(point));
        }
        // Some series paths (e.g. colorByPrimaryAxis, or negative bar
        // label positioning) wrap the tuple in an object of the shape
        // `{ value: [x, y], ... }` instead of passing the tuple
        // directly; clamp the wrapped tuple in place so those points
        // aren't skipped and left to be dropped by ECharts axis clipping.
        if (
          point &&
          typeof point === 'object' &&
          Array.isArray((point as { value?: unknown }).value)
        ) {
          const source = (point as { value: AxisPoint }).value;
          return withOriginalValue(point, source, clampPoint(source));
        }
        return point;
      });
      // Bars ignore per-datum symbols, so the arrow cap uses markPoint. A
      // down arrow's body points at the label above it, so lift that label.
      const liftsLabel =
        s.type !== 'bar' && (s as { label?: { show?: boolean } }).label?.show;
      const clampedMarks: { coord: AxisPoint; symbolRotate: number }[] = [];
      s.data = (clampedData as Record<string, unknown>[]).map(point => {
        const { value, originalValue } = point;
        if (!Array.isArray(value) || typeof originalValue !== 'number') {
          return point;
        }
        const pastMax = originalValue > (value[valueIndex] as number);
        const towardMax = isHorizontal ? -90 : 0;
        const coord = [...value];
        coord[categoryPos] =
          categoryIndex.get(coord[categoryPos]) ?? coord[categoryPos];
        clampedMarks.push({
          coord,
          symbolRotate: pastMax ? towardMax : towardMax + 180,
        });
        return pastMax || !liftsLabel
          ? point
          : {
              ...point,
              label: {
                ...(point.label as object),
                distance: CLAMP_ARROW_SIZE + 2,
              },
            };
      }) as typeof s.data;
      // Always set, even when empty, so a refresh that merges series by id
      // clears arrows left over from the previous render.
      Object.assign(s, {
        markPoint: {
          silent: true,
          symbol: 'arrow',
          symbolSize: CLAMP_ARROW_SIZE,
          itemStyle: {
            color: theme.colorBgContainer,
            borderColor: theme.colorTextSecondary,
            borderWidth: 1,
          },
          label: { show: false },
          data: clampedMarks,
        },
      });
    });
  }

  const withOffset =
    repeatedHourAxis?.withOffset ?? (<F>(formatter: F) => formatter);
  const xValueFormatter =
    xAxisDataType === GenericDataType.Temporal
      ? getTooltipTimeFormatter(tooltipTimeFormat, resolvedTimeGrain)
      : String;
  const tooltipFormatter = withOffset(xValueFormatter);
  let xAxisFormatter:
    | ((...args: any[]) => string)
    | StringConstructor
    | undefined;

  if (xAxisDataType === GenericDataType.Temporal) {
    xAxisFormatter = withOffset(
      getXAxisFormatter(xAxisTimeFormat, resolvedTimeGrain),
    );
  } else if (xAxisDataType === GenericDataType.Numeric) {
    xAxisFormatter = getNumberFormatter(
      xAxisNumberFormat ?? NumberFormats.SMART_NUMBER,
    );
  } else {
    xAxisFormatter = String;
  }

  const {
    setDataMask = () => {},
    setControlValue = () => {},
    onContextMenu,
    onLegendStateChanged,
    onLegendScroll,
  } = hooks;

  const addYAxisLabelOffset =
    !!yAxisTitle && convertInteger(yAxisTitleMargin) !== 0;
  const addXAxisLabelOffset =
    !!xAxisTitle && convertInteger(xAxisTitleMargin) !== 0;
  const legendData =
    colorByPrimaryAxis && groupBy.length === 0 && series.length > 0
      ? (() => {
          const [firstSeries] = series;
          const primaryAxisIndex = isHorizontal ? 1 : 0;
          if (firstSeries && Array.isArray(firstSeries.data)) {
            const names = (firstSeries.data as any[])
              .map(point => {
                if (point && typeof point === 'object' && 'value' in point) {
                  const val = point.value;
                  return String(
                    Array.isArray(val) ? val[primaryAxisIndex] : val,
                  );
                }
                if (Array.isArray(point)) {
                  return String(point[primaryAxisIndex]);
                }
                return String(point);
              })
              .filter(
                name => name !== '' && name !== 'undefined' && name !== 'null',
              );
            return Array.from(new Set(names));
          }
          return [];
        })()
      : rawSeries
          .filter(
            entry =>
              extractForecastSeriesContext(entry.name || '').type ===
              ForecastSeriesEnum.Observation,
          )
          .map(entry => getSeriesDisplayName(String(entry.name || '')))
          .concat(extractAnnotationLabels(annotationLayers));

  const sortedLegendData = [...legendData].sort((a: string, b: string) => {
    if (!legendSort) return 0;
    return legendSort === 'asc' ? a.localeCompare(b) : b.localeCompare(a);
  });
  const colorByPrimaryAxisLegendData = legendData.map(name => ({
    name,
    icon: 'roundRect',
  }));
  const isSmallChart = height < TIMESERIES_CONSTANTS.compactChartHeight;
  const usesCompactLayout = height <= TIMESERIES_CONSTANTS.compactChartHeight;
  const isLegendVisible = showLegend && !usesCompactLayout;
  const usesPrimaryAxisLegend = colorByPrimaryAxis && groupBy.length === 0;
  const resolvedLegendData = usesPrimaryAxisLegend
    ? colorByPrimaryAxisLegendData
    : sortedLegendData;
  const resolvedLegendNames = (
    usesPrimaryAxisLegend ? legendData : sortedLegendData
  ).map(String);
  const usesCustomLegend =
    isLegendVisible &&
    legendType === LegendType.Plain &&
    (legendOrientation === LegendOrientation.Top ||
      legendOrientation === LegendOrientation.Bottom ||
      legendOrientation === LegendOrientation.Left ||
      legendOrientation === LegendOrientation.Right);
  const nativeLegendVisible = isLegendVisible && !usesCustomLegend;
  // Use the exact final ordering ECharts receives. Forecast components share
  // a legend name, and ECharts takes the first matching series as its visual.
  const renderedSeries = dedupSeries(
    reorderForecastSeries([...series]) as SeriesOption[],
  );
  const getLegendLayout = (candidateLegendMargin?: string | number | null) => {
    const padding = getPadding(
      nativeLegendVisible,
      legendOrientation,
      addYAxisLabelOffset,
      zoomable,
      candidateLegendMargin,
      addXAxisLabelOffset,
      yAxisTitlePosition,
      convertInteger(yAxisTitleMargin),
      convertInteger(xAxisTitleMargin),
      isHorizontal,
    );

    return resolveLegendLayout({
      availableWidth:
        legendOrientation === LegendOrientation.Top ||
        legendOrientation === LegendOrientation.Bottom
          ? getHorizontalLegendAvailableWidth({
              chartWidth: width,
              orientation: legendOrientation,
              padding,
              zoomable,
            })
          : undefined,
      chartHeight: height,
      chartWidth: width,
      legendItems: resolvedLegendData,
      legendMargin: candidateLegendMargin,
      orientation: legendOrientation,
      show: nativeLegendVisible,
      showSelectors: !usesPrimaryAxisLegend && showSelectorLegend !== false,
      theme,
      type: legendType,
    });
  };
  // The fixed scroll legend allowance can exceed the entire card. Apply
  // the same cap as the HTML legend unless the author supplied a margin.
  const maxSideWidth = getTimeseriesLegendMaxWidth(width);
  const rightLegendWidth =
    nativeLegendVisible &&
    !isHorizontal &&
    legendOrientation === LegendOrientation.Right &&
    typeof legendMargin !== 'number' &&
    maxSideWidth < defaultLegendPadding[legendOrientation]
      ? maxSideWidth
      : undefined;
  const initialLegendLayout = getLegendLayout(rightLegendWidth ?? legendMargin);
  const legendLayout =
    nativeLegendVisible &&
    isHorizontal &&
    legendOrientation === LegendOrientation.Bottom &&
    initialLegendLayout.effectiveLegendType === LegendType.Plain
      ? getLegendLayout(initialLegendLayout.effectiveLegendMargin)
      : initialLegendLayout;
  const { effectiveLegendType } = legendLayout;
  const effectiveLegendMargin =
    isHorizontal &&
    legendOrientation === LegendOrientation.Bottom &&
    legendLayout.effectiveLegendType === LegendType.Scroll
      ? legendMargin
      : legendLayout.effectiveLegendMargin;
  const padding = getPadding(
    nativeLegendVisible,
    legendOrientation,
    addYAxisLabelOffset,
    zoomable,
    effectiveLegendMargin,
    addXAxisLabelOffset,
    yAxisTitlePosition,
    convertInteger(yAxisTitleMargin),
    convertInteger(xAxisTitleMargin),
    isHorizontal,
  );

  // Reduce grid padding for small charts to maximize the drawing area.
  // Keep enough top padding so the max label doesn't clip against the cell border.
  // Preserve bottom padding when zoomable, since getPadding() reserves space for the dataZoom slider.
  if (usesCompactLayout) {
    padding.top = Math.min(padding.top, 12);
    if (!zoomable) {
      padding.bottom = Math.min(padding.bottom, 5);
    }
  }

  // When showMaxLabel is true, ECharts may render a label at the axis
  // boundary that formats identically to the last data-point tick (e.g.
  // "2005" appears twice with Year grain), and hideOverlap must stay off so
  // that forced boundary label is never suppressed (#39899). Wrap the
  // formatter to suppress consecutive duplicate labels and to thin out
  // labels that would otherwise visually collide, since hideOverlap can no
  // longer do that for us. The spacing estimate assumes the axis runs along
  // the bottom of the chart (pixel width, character width); a horizontal
  // orientation chart puts the time axis on the side instead, so it falls
  // back to dedup-only there.
  const showMaxLabel =
    xAxisType === AxisType.Time &&
    xAxisLabelRotation === 0 &&
    !!resolvedTimeGrain;
  // "All" (interval === '0') means every label is meant to show, so the
  // spacing check below (which blanks labels that would otherwise visually
  // collide) has to be bypassed too, not just ECharts' own hideOverlap.
  const showAllLabels = xAxisLabelInterval === '0';
  const xAxisDomain: [number | undefined, number | undefined] =
    xAxisType === AxisType.Time
      ? getXAxisDomain([rebasedData as Record<string, unknown>[]], xAxisLabel)
      : [undefined, undefined];
  const boundaryFormatter = withOffset(
    getBoundaryTimeFormatter(xAxisTimeFormat, resolvedTimeGrain),
  );
  const plotWidth = Math.max(width - padding.left - padding.right, 0);
  const paddedExtentFormatter =
    xAxisType === AxisType.Time
      ? createPaddedExtentFloorFormatter(xAxisFormatter, ...xAxisDomain)
      : xAxisFormatter;
  const paddedExtentBoundaryFormatter =
    xAxisType === AxisType.Time
      ? createPaddedExtentFloorFormatter(boundaryFormatter, ...xAxisDomain)
      : boundaryFormatter;
  const deduplicatedFormatter = showMaxLabel
    ? isHorizontal
      ? createDedupXAxisFormatter(paddedExtentFormatter)
      : createSpacedXAxisFormatter(
          paddedExtentFormatter,
          ...xAxisDomain,
          plotWidth,
          showAllLabels,
          paddedExtentBoundaryFormatter,
        )
    : paddedExtentFormatter;

  const temporalTickValues = resolveTemporalTickValues(
    rebasedData,
    xAxisLabel,
    xAxisType,
    resolvedTimeGrain,
    annotationLayers,
  );

  const temporalAxisTickConfig = getTemporalAxisTickConfig(
    temporalTickValues,
    showMaxLabel,
    xAxisType,
    xAxisLabelRotation,
    showAllLabels ? 0 : xAxisLabelInterval,
    deduplicatedFormatter,
    isHorizontal,
    zoomable,
    seriesType === EchartsTimeseriesSeriesType.Bar &&
      boundaryLabelsFitUnderBars(
        xAxisDomain,
        resolvedTimeGrain,
        plotWidth,
        boundaryFormatter,
      ),
  );

  const parsedXAxisMinInterval = parseMinInterval(xAxisMinInterval);
  const parsedYAxisMinInterval = parseMinInterval(yAxisMinInterval);

  // Keep the full names for tooltips when they don't fit on the canvas.
  const titleOptions = {
    nameTruncate: { maxWidth: plotWidth },
    tooltip: { show: true },
  };
  const truncateXAxisTitle =
    !isHorizontal &&
    plotWidth > 0 &&
    !!xAxisTitle &&
    measureTextWidth(xAxisTitle, theme) > plotWidth;
  let xAxis: any = {
    type: xAxisType,
    name: xAxisTitle,
    ...(truncateXAxisTitle && titleOptions),
    nameGap: convertInteger(xAxisTitleMargin),
    nameLocation: 'middle',
    ...((xAxisType === AxisType.Category || xAxisType === AxisType.Time) && {
      triggerEvent: true,
    }),
    ...temporalAxisTickConfig,
    minorTick: { show: minorTicks },
    axisTick: {
      ...temporalAxisTickConfig.axisTick,
      show: axisTicks ? 'auto' : false,
    },
    ...(gridlines ? {} : { splitLine: { show: false } }),
    minInterval:
      parsedXAxisMinInterval ??
      (xAxisType === AxisType.Time && resolvedTimeGrain && !forceMaxInterval
        ? (TIMEGRAIN_TO_TIMESTAMP[
            resolvedTimeGrain as keyof typeof TIMEGRAIN_TO_TIMESTAMP
          ] ?? 0)
        : 0),
    maxInterval:
      xAxisType === AxisType.Time && resolvedTimeGrain && forceMaxInterval
        ? TIMEGRAIN_TO_TIMESTAMP[
            resolvedTimeGrain as keyof typeof TIMEGRAIN_TO_TIMESTAMP
          ]
        : undefined,
    ...getMinAndMaxFromBounds(
      xAxisType,
      truncateXAxis,
      xAxisMin,
      xAxisMax,
      seriesType,
    ),
  };

  // Adapt y-axis to chart height: three tiers based on available space.
  // >= 100px: full axis with proportional tick count
  // 60-99px: show only min/max boundary labels (splitNumber=1), hide lines/ticks
  // < 60px: hide all axis decorations, show line only
  const isMicroChart = height < TIMESERIES_CONSTANTS.microChartHeight;
  const yAxisSplitNumber = isMicroChart
    ? undefined
    : isSmallChart
      ? 1
      : Math.max(
          3,
          Math.floor(height / TIMESERIES_CONSTANTS.yAxisPixelsPerTick),
        );

  // A top title is centered over the Y axis. A long name can start
  // outside the canvas even when the chart itself is wide.
  const alignTopTitle =
    !isHorizontal &&
    !isSmallChart &&
    plotWidth > 0 &&
    yAxisTitlePosition === 'Top' &&
    !!yAxisTitle &&
    measureTextWidth(yAxisTitle, theme) > 2 * padding.left;
  let yAxis: any = {
    ...defaultYAxis,
    type: logAxis ? AxisType.Log : AxisType.Value,
    ...(yAxisSplitNumber !== undefined && { splitNumber: yAxisSplitNumber }),
    min: yAxisMin,
    max: yAxisMax,
    ...(parsedYAxisMinInterval !== undefined && {
      minInterval: parsedYAxisMinInterval,
    }),
    minorTick: { show: isSmallChart ? false : minorTicks },
    minorSplitLine: { show: isSmallChart ? false : minorSplitLine },
    splitLine: { show: isSmallChart ? false : gridlines },
    axisLabel: {
      show: isMicroChart ? false : valueAxisLabels,
      showMinLabel: isMicroChart ? false : valueAxisLabels,
      showMaxLabel: isMicroChart ? false : valueAxisLabels,
      hideOverlap: true,
      formatter: getYAxisFormatter(
        metrics,
        forcePercentFormatter,
        customFormatters,
        defaultFormatter,
        yAxisFormat,
      ),
    },
    axisTick: { show: isSmallChart ? false : axisTicks },
    scale: truncateYAxis,
    name: isSmallChart ? undefined : yAxisTitle,
    ...(alignTopTitle && {
      ...titleOptions,
      nameTextStyle: { align: 'left' },
    }),
    nameGap: convertInteger(yAxisTitleMargin),
    nameLocation: yAxisTitlePosition === 'Left' ? 'middle' : 'end',
  };

  // Increase right padding for rotated time axis labels to prevent
  // the last label from being clipped at the chart boundary.
  if (
    xAxisType === AxisType.Time &&
    xAxisLabelRotation !== 0 &&
    !isHorizontal
  ) {
    // Rotating the labels alone cannot separate them on a very narrow plot.
    if (rightLegendWidth !== undefined && !showAllLabels) {
      xAxis.axisLabel.hideOverlap = true;
    }
    padding.right = Math.max(
      padding.right || 0,
      TIMESERIES_CONSTANTS.gridOffsetRight +
        Math.ceil(
          Math.abs(Math.sin((xAxisLabelRotation * Math.PI) / 180)) * 80,
        ),
    );
  }

  if (rightLegendWidth !== undefined) {
    // ECharts stops moving the axis once the plot reaches its minimum
    // width. Allow for the extra padding from rotated time labels, too.
    const available = Math.max(0, width - padding.left - padding.right);
    yAxis.axisLabel.width = Math.min(rightLegendWidth, available);
    yAxis.axisLabel.overflow = 'truncate';
    yAxis.tooltip = { show: true };
  }

  if (isHorizontal) {
    [xAxis, yAxis] = [yAxis, xAxis];
    [padding.bottom, padding.left] = [padding.left, padding.bottom];
    // Increase right padding for horizontal bar charts to ensure value and average labels are visible
    if (
      seriesType === EchartsTimeseriesSeriesType.Bar &&
      (showValue || isAverageLabelVisible)
    ) {
      padding.right = Math.max(
        padding.right || 0,
        TIMESERIES_CONSTANTS.horizontalBarLabelRightPadding,
      );
    }
  } else if (isAverageLabelBesidePlot) {
    padding.right =
      (padding.right || 0) +
      Math.max(...averageLabelLines.map(line => measureTextWidth(line, theme)));
  }

  // Looked up per tooltip row; built once since the formatter runs on every mousemove.
  const symbolBySeriesName = new Map<string, string>();
  series.forEach(s => {
    const { symbol } = s as { symbol?: unknown };
    if (typeof s.name === 'string' && typeof symbol === 'string') {
      symbolBySeriesName.set(s.name, symbol);
    }
  });

  const echartOptions: EChartsCoreOption = {
    useUTC: true,
    ...(seriesType === EchartsTimeseriesSeriesType.Bar &&
    resolvedValueLabelPosition === BarValueLabelPosition.Auto
      ? { darkMode: isThemeDark(theme) }
      : {}),
    grid: {
      ...defaultGrid,
      ...padding,
      // On constrained grids, let ECharts fit the axes to the canvas.
      // Legacy containLabel subtracts ticks from the remaining plot.
      containLabel: !usesCompactLayout && rightLegendWidth === undefined,
    },
    xAxis,
    yAxis,
    tooltip: {
      ...getDefaultTooltip(refs),
      show: !inContextMenu,
      trigger: richTooltip ? 'axis' : 'item',
      formatter: (params: any) => {
        const [xIndex, yIndex] = isHorizontal ? [1, 0] : [0, 1];
        // For axis tooltips, prefer axisValue/axisValueLabel which contains the full label
        // even when the axis label is visually truncated
        const xValue: number = richTooltip
          ? (params[0].axisValue ??
            params[0].axisValueLabel ??
            params[0].value[xIndex])
          : params.value[xIndex];
        const forecastValue: CallbackDataParams[] = richTooltip
          ? params
          : [params];
        const sortedKeys = collapseForecastKeys(
          extractTooltipKeys(
            forecastValue,
            yIndex,
            richTooltip,
            tooltipSortByMetric,
          ),
        );
        const filteredForecastValue = forecastValue.filter(
          (item: CallbackDataParams) =>
            !annotationLayers.some(
              (annotation: AnnotationLayer) =>
                item.seriesName === annotation.name,
            ),
        );
        const forecastValues: Record<string, ForecastValue> =
          extractForecastValuesFromTooltipParams(forecastValue, isHorizontal);

        const filteredForecastValues: Record<string, ForecastValue> =
          extractForecastValuesFromTooltipParams(
            filteredForecastValue,
            isHorizontal,
          );

        const isForecast = Object.values(forecastValues).some(
          value =>
            value.forecastTrend || value.forecastLower || value.forecastUpper,
        );

        // Resolve the value formatter per series so each metric keeps its own
        // D3/currency format, matching how the series labels are formatted.
        // Without the series key, `getCustomFormatter` returns undefined for
        // multi-metric charts and every row falls back to `defaultFormatter`,
        // rendering the y-axis/currency format for all metrics.
        //
        // The tooltip key is the rendered series name, so map a series renamed
        // by getSeriesDisplayName back to its data key, then resolve it through
        // `labelMap`, whose values lead with the raw metric label. Series
        // renamed whole by rebaseForecastDatum (a metric's own column with a
        // verbose_name) are absent from that map, so fall back to
        // the verbose-name inversion, as MixedTimeseries does. A Percentage or
        // Ratio comparison row is dimensionless rather than a value in the
        // metric's units, so it takes its own formatter instead of the metric's.
        const getSeriesFormatter = (seriesName: string) => {
          if (forcePercentFormatter) {
            return percentFormatter;
          }
          const seriesKey = dataKeyByDisplayName.get(seriesName) ?? seriesName;
          return (
            getComparisonFormatter(seriesKey) ??
            getCustomFormatter(
              customFormatters,
              metrics,
              labelMap?.[seriesKey]?.[0] ?? inverted[seriesKey],
            ) ??
            defaultFormatter
          );
        };

        // The total row aggregates every series, so it keeps the chart-level
        // formatter rather than any single metric's format.
        const formatter = forcePercentFormatter
          ? percentFormatter
          : (getCustomFormatter(customFormatters, metrics) ?? defaultFormatter);

        const total = Object.values(filteredForecastValues).reduce(
          (acc, value) =>
            value.observation !== undefined ? acc + value.observation : acc,
          0,
        );
        const allowTotal = Boolean(isMultiSeries) && richTooltip && !isForecast;
        const showPercentage =
          allowTotal && !forcePercentFormatter && showTooltipPercentage;
        const keys = Object.keys(forecastValues);
        // Each plotted row is grouped with the tooltip-only rows shown
        // directly beneath it.
        const rowGroups: string[][][] = [];
        let focusedGroup: number | undefined;
        sortedKeys
          .filter(key => keys.includes(key))
          .forEach(key => {
            const value = forecastValues[key];
            // tooltip-only values are keyed off the data key, so map a series
            // renamed by its metric's verbose name back to it first
            const seriesDimsKey = getTooltipSeriesKey(
              dataKeyByDisplayName.get(key) ?? key,
            );
            // A zero-valued series is left out of a stacked tooltip, unless
            // it carries non-zero tooltip-only values.
            if (
              value.observation === 0 &&
              stack &&
              !hasNonZeroTooltipValue(
                tooltipMetricSpecs,
                tooltipValues,
                seriesDimsKey,
                xValue,
              )
            ) {
              return;
            }
            const row = formatForecastTooltipSeries({
              ...value,
              seriesName: key,
              symbol: symbolBySeriesName.get(key),
              formatter: getSeriesFormatter(key),
              truncation: tooltipTruncation,
            });

            const annotationRow = annotationLayers.some(
              item => item.name === key,
            );

            if (
              showPercentage &&
              value.observation !== undefined &&
              !annotationRow
            ) {
              row.push(
                percentFormatter.format(value.observation / (total || 1)),
              );
            }
            rowGroups.push([
              row,
              ...(annotationRow
                ? []
                : getTooltipMetricRows(
                    tooltipMetricSpecs,
                    tooltipValues,
                    seriesDimsKey,
                    xValue,
                  )),
            ]);
            if (key === focusedSeries) {
              focusedGroup = rowGroups.length - 1;
            }
          });
        // Stacked charts list the topmost series first. Whole groups are
        // reversed, not single rows, so tooltip-only rows stay beneath their
        // plotted row.
        if (stack) {
          rowGroups.reverse();
          if (focusedGroup !== undefined) {
            focusedGroup = rowGroups.length - focusedGroup - 1;
          }
        }
        const rows: string[][] = [];
        let focusedRow: number | undefined;
        rowGroups.forEach((group, groupIndex) => {
          if (groupIndex === focusedGroup) {
            focusedRow = rows.length;
          }
          rows.push(...group);
        });
        if (allowTotal && showTooltipTotal) {
          const totalRow = [t('Total'), formatter.format(total)];
          if (showPercentage) {
            totalRow.push(percentFormatter.format(1));
          }
          rows.push(totalRow);
        }
        return tooltipHtml(
          rows,
          withTimezone(
            truncateLabel(tooltipFormatter(xValue), tooltipTruncation),
            timezone,
          ),
          focusedRow,
          tooltipTruncation,
        );
      },
    },
    legend: {
      ...getLegendProps(
        effectiveLegendType,
        legendOrientation,
        nativeLegendVisible,
        theme,
        showSelectorLegend,
        zoomable,
        legendState,
        padding,
        rightLegendWidth,
      ),
      scrollDataIndex: getLegendScrollDataIndex(
        legendIndex,
        resolvedLegendData.length,
      ),
      data: resolvedLegendData,
      // Disable legend selection and buttons when colorByPrimaryAxis is enabled
      ...(usesPrimaryAxisLegend
        ? {
            selectedMode: false, // Disable clicking legend items
            selector: false, // Hide All/Invert buttons
          }
        : {}),
      ...(nativeLegendVisible &&
      effectiveLegendType === LegendType.Scroll &&
      !usesPrimaryAxisLegend
        ? { selector: false }
        : {}),
    },
    series: renderedSeries,
    // A hidden toolbox still registers its dataZoom feature, which filters
    // out points (e.g. wide confidence bands) even when zooming is disabled.
    toolbox: zoomable
      ? {
          top: TIMESERIES_CONSTANTS.toolboxTop,
          right: TIMESERIES_CONSTANTS.toolboxRight,
          feature: {
            dataZoom: {
              ...(stack ? { yAxisIndex: false } : {}), // disable y-axis zoom for stacked charts
              title: {
                zoom: t('zoom area'),
                back: t('restore zoom'),
              },
            },
          },
        }
      : undefined,
    dataZoom: zoomable
      ? [
          {
            type: 'slider',
            start: TIMESERIES_CONSTANTS.dataZoomStart,
            end: TIMESERIES_CONSTANTS.dataZoomEnd,
            bottom: TIMESERIES_CONSTANTS.zoomBottom,
            ...(!isHorizontal && xAxisType === AxisType.Time
              ? getZoomLabelOptions(width, xAxisDomain, boundaryFormatter)
              : {}),
            yAxisIndex: isHorizontal ? 0 : undefined,
          },
          {
            type: 'inside',
            yAxisIndex: 0,
            zoomOnMouseWheel: false,
            moveOnMouseWheel: true,
          },
          {
            type: 'inside',
            xAxisIndex: 0,
            zoomOnMouseWheel: false,
            moveOnMouseWheel: true,
          },
        ]
      : [],
  };

  // Cross-filtering and drill-by in EchartsTimeseries resolve a clicked
  // series through `labelMap` by its rendered name, so key the renamed series
  // by their display names too.
  const displayLabelMap: { [key: string]: string[] } = { ...labelMap };
  dataKeyByDisplayName.forEach((dataKey, displayName) => {
    if (hasOwn(labelMap, dataKey)) {
      displayLabelMap[displayName] = labelMap[dataKey];
    }
  });

  const onFocusedSeries = (seriesName: string | null) => {
    focusedSeries = seriesName;
  };

  let customEchartOptions;
  try {
    // Parse custom EChart options safely using AST analysis
    // This replaces the unsafe `new Function()` approach with a secure parser
    // that only allows static data structures (no function callbacks)
    customEchartOptions = safeParseEChartOptions(_echartOptions);
  } catch (_) {
    customEchartOptions = undefined;
  }

  const mergedEchartOptions = customEchartOptions
    ? mergeCustomEChartOptions(echartOptions, customEchartOptions)
    : echartOptions;
  const viableEchartOptions = getViableTimeseriesEchartOptions(
    mergedEchartOptions,
    height,
    zoomable,
  );
  const mergedSeries = viableEchartOptions.series;
  const finalSeries = Array.isArray(mergedSeries)
    ? (mergedSeries as SeriesOption[])
    : mergedSeries && typeof mergedSeries === 'object'
      ? [mergedSeries as SeriesOption]
      : renderedSeries;
  const mergedGrid = Array.isArray(viableEchartOptions.grid)
    ? viableEchartOptions.grid[0]
    : viableEchartOptions.grid;
  const finalGrid =
    mergedGrid && typeof mergedGrid === 'object' ? mergedGrid : padding;
  const customLegend = usesCustomLegend
    ? buildTimeseriesCustomLegend({
        fallbackColor: theme.colorTextSecondary,
        grid: {
          bottom:
            typeof finalGrid.bottom === 'number' ||
            typeof finalGrid.bottom === 'string'
              ? finalGrid.bottom
              : padding.bottom,
          top:
            typeof finalGrid.top === 'number' ||
            typeof finalGrid.top === 'string'
              ? finalGrid.top
              : padding.top,
        },
        interactive: !usesPrimaryAxisLegend,
        showSelectors: !usesPrimaryAxisLegend && showSelectorLegend !== false,
        legendNames: resolvedLegendNames,
        legendState,
        orientation: legendOrientation,
        series: finalSeries,
      })
    : undefined;
  const finalEchartOptions = usesCustomLegend
    ? {
        ...viableEchartOptions,
        legend: {
          ...(viableEchartOptions.legend as Record<string, unknown>),
          show: false,
        },
      }
    : viableEchartOptions;

  return {
    customLegend,
    echartOptions: finalEchartOptions,
    emitCrossFilters,
    formData,
    groupby: groupBy,
    height,
    labelMap: displayLabelMap,
    selectedValues,
    setDataMask,
    setControlValue,
    width,
    legendData,
    onContextMenu,
    onLegendStateChanged,
    onFocusedSeries,
    xValueFormatter,
    xAxis: {
      label: xAxisLabel,
      column: xAxisColumn,
      type: xAxisType,
      toWallTime: repeatedHourAxis?.toWallTime,
    },
    resolvedTimeGrain,
    refs,
    coltypeMapping: dataTypes,
    onLegendScroll,
  };
}
