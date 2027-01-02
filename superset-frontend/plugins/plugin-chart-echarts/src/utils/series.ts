/* eslint-disable no-underscore-dangle */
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
  AnnotationLayer,
  AxisType,
  ChartDataResponseResult,
  DataRecord,
  DataRecordValue,
  DTTM_ALIAS,
  ensureIsArray,
  isTimeseriesAnnotationLayer,
  LegendState,
  normalizeTimestamp,
  NumberFormats,
  NumberFormatter,
  TimeFormatter,
  ValueFormatter,
} from '@superset-ui/core';
import { SupersetTheme } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import { SortSeriesType, LegendPaddingType } from '@superset-ui/chart-controls';
import { format } from 'echarts/core';
import type { LegendComponentOption } from 'echarts/components';
import type { SeriesOption } from 'echarts';
import {
  escape,
  isEmpty,
  maxBy,
  meanBy,
  minBy,
  orderBy,
  sumBy,
} from 'lodash-es';
import {
  NULL_STRING,
  StackControlsValue,
  TIMEGRAIN_TO_TIMESTAMP,
  TIMESERIES_CONSTANTS,
  WEEKLY_TIME_GRAINS,
} from '../constants';
import {
  EchartsTimeseriesSeriesType,
  LegendOrientation,
  LegendType,
  StackType,
} from '../types';
import { defaultLegendPadding } from '../defaults';
import { isConfidenceBandSeries } from './forecast';
import { coerceTemporalMs } from './formatters';

function isDefined<T>(value: T | undefined | null): boolean {
  return value !== undefined && value !== null;
}

const DEFAULT_LEGEND_ITEM_GAP = 10;
const DEFAULT_LEGEND_ICON_WIDTH = 25;
const LEGEND_ICON_LABEL_GAP = 5;
const LEGEND_HORIZONTAL_SIDE_GUTTER = 16;
const LEGEND_HORIZONTAL_ROW_HEIGHT = 24;
// Cap the reserved horizontal legend margin so an overflowing legend can't eat the plot.
const MAX_LEGEND_MARGIN_RATIO = 0.4;
const LEGEND_VERTICAL_SIDE_GUTTER = 16;
const LEGEND_SELECTOR_GAP = 10;
const LEGEND_MARGIN_GUTTER = 45;
// ECharts does not expose pre-render measurements for plain legends, so these
// values intentionally overestimate selector space to avoid clipping.
const ESTIMATED_LEGEND_SELECTOR_WIDTH = 112;
// Keyed on every distinct legend label ever measured, so an unbounded cache
// could grow with high-cardinality data over a long session. Cap it and evict
// the least-recently-used entry once full.
const TEXT_WIDTH_CACHE_MAX_SIZE = 2000;
const TEXT_WIDTH_CACHE = new Map<string, number>();
// Approximate glyph width as a fraction of the font size, used to estimate
// text width when canvas measurement is unavailable (e.g. SSR).
const APPROX_CHAR_WIDTH_RATIO = 0.62;

function getTextMeasureContext(
  theme: SupersetTheme,
): CanvasRenderingContext2D | null {
  if (typeof document === 'undefined') {
    return null;
  }
  const context = document.createElement('canvas').getContext('2d');
  if (context) {
    context.font = `${theme.fontSizeSM}px ${theme.fontFamily}`;
  }
  return context;
}

function estimateTextWidth(text: string, theme: SupersetTheme): number {
  return text.length * theme.fontSizeSM * APPROX_CHAR_WIDTH_RATIO;
}

type LegendDataItem =
  | string
  | number
  | null
  | undefined
  | { name?: string | number | null };

export type LegendLayoutResult = {
  effectiveMargin?: number;
  effectiveType: LegendType;
};

function getLegendLabel(item: LegendDataItem): string {
  if (typeof item === 'string' || typeof item === 'number') {
    return String(item);
  }

  if (item?.name === undefined || item.name === null) {
    return '';
  }

  return String(item.name);
}

export function measureTextWidth(text: string, theme: SupersetTheme): number {
  const cacheKey = `${theme.fontFamily}:${theme.fontSizeSM}:${text}`;
  const cachedWidth = TEXT_WIDTH_CACHE.get(cacheKey);
  if (cachedWidth !== undefined) {
    // Re-insert so the Map's iteration order (used for LRU eviction below)
    // reflects recency, not just insertion order.
    TEXT_WIDTH_CACHE.delete(cacheKey);
    TEXT_WIDTH_CACHE.set(cacheKey, cachedWidth);
    return cachedWidth;
  }

  const context = getTextMeasureContext(theme);
  const width = context
    ? context.measureText(text).width
    : estimateTextWidth(text, theme);

  if (TEXT_WIDTH_CACHE.size >= TEXT_WIDTH_CACHE_MAX_SIZE) {
    const oldestKey = TEXT_WIDTH_CACHE.keys().next().value;
    if (oldestKey !== undefined) {
      TEXT_WIDTH_CACHE.delete(oldestKey);
    }
  }
  TEXT_WIDTH_CACHE.set(cacheKey, width);
  return width;
}

/**
 * Measures the horizontal space `text` occupies when rendered at the theme's
 * small font size, taking the larger of the advance width and the painted ink
 * extent. Glyphs such as italics, or glyphs whose ink overhangs the pen
 * advance, can paint past the advance width, so reserving only the advance
 * width can clip them. Falls back to an approximate width when canvas is
 * unavailable (e.g. SSR), or to the advance width when the browser does not
 * report bounding-box metrics.
 */
export function measureTextInkWidth(
  text: string,
  theme: SupersetTheme,
): number {
  const context = getTextMeasureContext(theme);
  if (!context) {
    return estimateTextWidth(text, theme);
  }
  const metrics = context.measureText(text);
  const inkWidth =
    (metrics.actualBoundingBoxLeft ?? 0) +
    (metrics.actualBoundingBoxRight ?? 0);
  return Math.max(metrics.width, inkWidth);
}

function hasLegendLabel(item: LegendDataItem): boolean {
  if (item === null || item === undefined) {
    return false;
  }

  if (typeof item === 'object') {
    return item.name !== null && item.name !== undefined;
  }

  return true;
}

function getLegendLabels(items: LegendDataItem[]): string[] {
  return items.filter(hasLegendLabel).map(getLegendLabel);
}

/**
 * Measures a legend label, clamped to `maxLabelWidth` when the legend
 * truncates its text at that width, so layout estimates match what ECharts
 * actually renders.
 */
function measureLegendLabelWidth(
  label: string,
  theme: SupersetTheme,
  maxLabelWidth?: number,
): number {
  const width = measureTextWidth(label, theme);
  return maxLabelWidth !== undefined && maxLabelWidth > 0
    ? Math.min(width, maxLabelWidth)
    : width;
}

function getLegendItemWidths(
  labels: string[],
  theme: SupersetTheme,
  maxLabelWidth?: number,
): number[] {
  return labels.map(
    label =>
      DEFAULT_LEGEND_ICON_WIDTH +
      LEGEND_ICON_LABEL_GAP +
      measureLegendLabelWidth(label, theme, maxLabelWidth),
  );
}

function estimateHorizontalLegendRows(
  labels: string[],
  chartWidth: number,
  showSelectors: boolean,
  theme: SupersetTheme,
  maxLabelWidth?: number,
): number {
  const availableWidth = Math.max(
    chartWidth - LEGEND_HORIZONTAL_SIDE_GUTTER,
    0,
  );
  if (availableWidth === 0) {
    return Infinity;
  }

  const legendItemWidths = getLegendItemWidths(labels, theme, maxLabelWidth);

  if (legendItemWidths.length === 0) {
    if (showSelectors && ESTIMATED_LEGEND_SELECTOR_WIDTH > availableWidth) {
      return Infinity;
    }
    return 1;
  }

  let rows = 1;
  let rowWidth = 0;

  for (const itemWidth of legendItemWidths) {
    if (itemWidth > availableWidth) {
      return Infinity;
    }

    const nextWidth =
      rowWidth === 0
        ? itemWidth
        : rowWidth + DEFAULT_LEGEND_ITEM_GAP + itemWidth;
    if (rowWidth > 0 && nextWidth > availableWidth) {
      rows += 1;
      rowWidth = itemWidth;
    } else {
      rowWidth = nextWidth;
    }
  }

  if (showSelectors) {
    if (ESTIMATED_LEGEND_SELECTOR_WIDTH > availableWidth) {
      return Infinity;
    }
    const selectorWidth =
      rowWidth === 0
        ? ESTIMATED_LEGEND_SELECTOR_WIDTH
        : rowWidth + LEGEND_SELECTOR_GAP + ESTIMATED_LEGEND_SELECTOR_WIDTH;
    if (selectorWidth > availableWidth) {
      rows += 1;
    }
  }

  return rows;
}

export function getHorizontalLegendAvailableWidth({
  chartWidth,
  orientation,
  padding,
  zoomable = false,
}: {
  chartWidth: number;
  orientation: LegendOrientation.Top | LegendOrientation.Bottom;
  padding?: LegendPaddingType;
  zoomable?: boolean;
}): number {
  let availableWidth = chartWidth - (padding?.left ?? 0);

  if (orientation === LegendOrientation.Top && zoomable) {
    availableWidth -= TIMESERIES_CONSTANTS.legendTopRightOffset;
  }

  return Math.max(availableWidth, 0);
}

function getLongestLegendLabelWidth(
  labels: string[],
  theme: SupersetTheme,
  maxLabelWidth?: number,
): number {
  return labels.reduce(
    (maxWidth, label) =>
      Math.max(maxWidth, measureLegendLabelWidth(label, theme, maxLabelWidth)),
    0,
  );
}

function isHorizontalLegendOrientation(
  orientation: LegendOrientation,
): orientation is LegendOrientation.Top | LegendOrientation.Bottom {
  return (
    orientation === LegendOrientation.Top ||
    orientation === LegendOrientation.Bottom
  );
}

function getHorizontalPlainLegendLayout({
  availableHeight,
  availableWidth,
  currentMargin,
  legendLabels,
  maxLabelWidth,
  orientation,
  showSelectors,
  theme,
}: {
  availableHeight: number;
  availableWidth: number;
  currentMargin: number;
  legendLabels: string[];
  maxLabelWidth?: number;
  orientation: LegendOrientation.Top | LegendOrientation.Bottom;
  showSelectors: boolean;
  theme: SupersetTheme;
}): LegendLayoutResult {
  const rowCount = estimateHorizontalLegendRows(
    legendLabels,
    availableWidth,
    showSelectors,
    theme,
    maxLabelWidth,
  );
  const rowsForMargin = Number.isFinite(rowCount)
    ? rowCount
    : legendLabels.length;
  const requiredMargin =
    defaultLegendPadding[orientation] +
    Math.max(0, rowsForMargin - 1) * LEGEND_HORIZONTAL_ROW_HEIGHT;
  const boundedMargin =
    availableHeight > 0
      ? Math.min(requiredMargin, availableHeight * MAX_LEGEND_MARGIN_RATIO)
      : requiredMargin;

  return {
    effectiveMargin: Math.max(currentMargin, boundedMargin),
    effectiveType: LegendType.Plain,
  };
}

function getVerticalPlainLegendLayout({
  availableWidth,
  currentMargin,
  legendLabels,
  maxLabelWidth,
  showSelectors,
  theme,
}: {
  availableWidth: number;
  currentMargin: number;
  legendLabels: string[];
  maxLabelWidth?: number;
  showSelectors: boolean;
  theme: SupersetTheme;
}): LegendLayoutResult {
  if (legendLabels.length === 0) {
    return {
      effectiveMargin: currentMargin,
      effectiveType: LegendType.Plain,
    };
  }

  const requiredSelectorMargin = showSelectors
    ? ESTIMATED_LEGEND_SELECTOR_WIDTH + LEGEND_VERTICAL_SIDE_GUTTER
    : 0;
  const requiredMargin = Math.ceil(
    Math.max(
      getLongestLegendLabelWidth(legendLabels, theme, maxLabelWidth) +
        LEGEND_MARGIN_GUTTER,
      requiredSelectorMargin,
    ),
  );
  const boundedMargin =
    availableWidth > 0
      ? Math.min(requiredMargin, availableWidth * MAX_LEGEND_MARGIN_RATIO)
      : requiredMargin;

  return {
    effectiveMargin: Math.max(currentMargin, boundedMargin),
    effectiveType: LegendType.Plain,
  };
}

export function getLegendLayoutResult({
  availableHeight,
  availableWidth,
  chartHeight,
  chartWidth,
  legendItems = [],
  legendMargin,
  maxLabelWidth,
  orientation,
  show,
  showSelectors = true,
  theme,
  type,
}: {
  // Raw chart dimensions. Use availableWidth/availableHeight when other chart
  // UI elements reserve legend space before ECharts lays out the legend.
  availableHeight?: number;
  availableWidth?: number;
  chartHeight: number;
  chartWidth: number;
  legendItems?: LegendDataItem[];
  legendMargin?: string | number | null;
  // Width at which legend text is truncated (see `getLegendProps`'s
  // `maxLegendTextWidth`). Labels are measured no wider than this.
  maxLabelWidth?: number;
  orientation: LegendOrientation;
  show: boolean;
  showSelectors?: boolean;
  theme: SupersetTheme;
  type: LegendType;
}): LegendLayoutResult {
  if (!show || type !== LegendType.Plain) {
    return { effectiveType: type };
  }

  const resolvedLegendMargin =
    typeof legendMargin === 'number'
      ? legendMargin
      : defaultLegendPadding[orientation];
  const legendLabels = getLegendLabels(legendItems);
  const resolvedAvailableWidth = availableWidth ?? chartWidth;
  const resolvedAvailableHeight = availableHeight ?? chartHeight;

  if (isHorizontalLegendOrientation(orientation)) {
    return getHorizontalPlainLegendLayout({
      availableHeight: resolvedAvailableHeight,
      availableWidth: resolvedAvailableWidth,
      currentMargin: resolvedLegendMargin,
      legendLabels,
      maxLabelWidth,
      orientation,
      showSelectors,
      theme,
    });
  }

  return getVerticalPlainLegendLayout({
    availableWidth: resolvedAvailableWidth,
    currentMargin: resolvedLegendMargin,
    legendLabels,
    maxLabelWidth,
    showSelectors,
    theme,
  });
}

export function extractDataTotalValues(
  data: DataRecord[],
  opts: {
    stack: StackType;
    percentageThreshold: number;
    xAxisCol: string;
    legendState?: LegendState;
    extraMetricLabels?: string[];
  },
): {
  totalStackedValues: number[];
  thresholdValues: number[];
} {
  const totalStackedValues: number[] = [];
  const thresholdValues: number[] = [];
  const {
    stack,
    percentageThreshold,
    xAxisCol,
    legendState,
    extraMetricLabels,
  } = opts;
  const excludedKeys = new Set([xAxisCol, ...(extraMetricLabels ?? [])]);
  if (stack) {
    data.forEach(datum => {
      const values = Object.keys(datum).reduce((prev, curr) => {
        if (excludedKeys.has(curr)) {
          return prev;
        }
        if (legendState && !legendState[curr]) {
          return prev;
        }
        // confidence bands are not rendered in a stack
        if (isConfidenceBandSeries(curr)) {
          return prev;
        }
        const value = datum[curr] || 0;
        // Query results with integers beyond Number.MAX_SAFE_INTEGER are
        // parsed as native BigInt (see
        // packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
        // Normalize to Number before summing so BigInt and Number values
        // can be combined without throwing (see #36401).
        const numericValue =
          typeof value === 'bigint' ? Number(value) : (value as number);
        return prev + numericValue;
      }, 0);
      totalStackedValues.push(values);
      thresholdValues.push(((percentageThreshold || 0) / 100) * values);
    });
  }
  return {
    totalStackedValues,
    thresholdValues,
  };
}

const DEFAULT_STACK_GROUP = '__default__';

/**
 * Computes, per stack group, which series index is the "topmost" (i.e. the
 * series that should display the value label) for each data point.
 *
 * When a stackDimension splits bars into separate ECharts stack groups the
 * computation must be done independently per group, otherwise only the
 * globally-last series is flagged and all other groups miss their label.
 *
 * @param series      The raw series array (parallel to the rendered series).
 * @param opts.stack           Whether stacking is active.
 * @param opts.onlyTotal       Whether to show only the stack total.
 * @param opts.isHorizontal    Whether the chart is horizontal.
 * @param opts.legendState     Active legend state (hidden series are skipped).
 * @param opts.seriesStackIds  Optional per-series stack-group key (parallel to
 *                             `series`). Defaults to a single shared group.
 * @param opts.seriesIndexOffset  Rendered index of `series[0]`, for charts
 *                             that render other series before these ones.
 * @returns A `Record<stackGroupKey, number[]>` where each inner array maps
 *          `dataIndex → seriesIndex` of the topmost series in that group.
 */
export function extractShowValueIndexes(
  series: SeriesOption[],
  opts: {
    stack: StackType;
    onlyTotal?: boolean;
    isHorizontal?: boolean;
    legendState?: LegendState;
    seriesStackIds?: string[];
    seriesIndexOffset?: number;
  },
): Record<string, number[]> {
  const result: Record<string, number[]> = Object.create(null);
  const {
    legendState,
    stack,
    isHorizontal,
    onlyTotal,
    seriesStackIds,
    seriesIndexOffset = 0,
  } = opts;
  if (!stack) {
    return result;
  }

  // Confidence bands are dropped when the chart is stacked, so they take no
  // place in the rendered series that these indexes point into.
  let skippedBands = 0;
  series.forEach((entry, rawIndex) => {
    if (isConfidenceBandSeries(entry.name)) {
      skippedBands += 1;
      return;
    }
    const seriesIndex = rawIndex - skippedBands;
    const stackGroup = seriesStackIds?.[rawIndex] ?? DEFAULT_STACK_GROUP;
    if (!Object.prototype.hasOwnProperty.call(result, stackGroup)) {
      result[stackGroup] = [];
    }
    const showValueIndexes = result[stackGroup];

    const { data = [] } = entry;
    (data as [any, number][]).forEach((datum, dataIndex) => {
      if (entry.id && legendState && !legendState[entry.id]) {
        return;
      }
      const numericValue = datum[isHorizontal ? 0 : 1];
      if (!onlyTotal && numericValue !== null) {
        showValueIndexes[dataIndex] = seriesIndex;
      }
      if (onlyTotal) {
        if (numericValue > 0) {
          showValueIndexes[dataIndex] = seriesIndex;
        }
        if (!showValueIndexes[dataIndex] && numericValue !== null) {
          showValueIndexes[dataIndex] = seriesIndex;
        }
      }
    });
  });

  if (seriesIndexOffset) {
    Object.values(result).forEach(showValueIndexes => {
      showValueIndexes.forEach((seriesIndex, dataIndex) => {
        showValueIndexes[dataIndex] = seriesIndex + seriesIndexOffset;
      });
    });
  }

  return result;
}

export function sortAndFilterSeries(
  rows: DataRecord[],
  xAxis: string,
  extraMetricLabels: any[],
  sortSeriesType?: SortSeriesType,
  sortSeriesAscending?: boolean,
): string[] {
  const seriesNames = Object.keys(rows[0])
    .filter(key => key !== xAxis)
    .filter(key => !extraMetricLabels.includes(key));

  let aggregator: (name: string) => { name: string; value: any };

  switch (sortSeriesType) {
    case SortSeriesType.Sum:
      aggregator = name => ({ name, value: sumBy(rows, name) });
      break;
    case SortSeriesType.Min:
      aggregator = name => ({ name, value: minBy(rows, name)?.[name] });
      break;
    case SortSeriesType.Max:
      aggregator = name => ({ name, value: maxBy(rows, name)?.[name] });
      break;
    case SortSeriesType.Avg:
      aggregator = name => ({ name, value: meanBy(rows, name) });
      break;
    default: {
      const collator = new Intl.Collator(undefined, {
        numeric: true,
        sensitivity: 'base',
      });
      return seriesNames.sort((a, b) =>
        sortSeriesAscending ? collator.compare(a, b) : collator.compare(b, a),
      );
    }
  }

  const sortedValues = seriesNames.map(aggregator);

  return orderBy(
    sortedValues,
    ['value', 'name'],
    [sortSeriesAscending ? 'asc' : 'desc', 'asc'],
  ).map(({ name }) => name);
}

/**
 * Sum (or, for a decomposable aggregate like MIN/MAX, the matching rollup)
 * of a specific set of columns, used to order the rows of a multi-series
 * chart by one metric once dimensions have pivoted that metric into a
 * column per series.
 *
 * `aggregation` lets the rollup match the underlying metric's own
 * aggregate function when that recovers the correct ungrouped value: the
 * ungrouped MIN/MAX of a column equals the MIN/MAX of its per-dimension
 * MIN/MAX values, the same way the ungrouped SUM equals the sum of its
 * per-dimension sums. It defaults to Sum (correct for SUM and COUNT, and
 * the prior behavior for every other case). AVG and COUNT DISTINCT are not
 * decomposable this way from already-aggregated values and are not
 * special-cased here: ordering by one of those with dimensions set remains
 * a known limitation.
 */
export type XAxisSortBySumOfColumns = {
  sumOfColumns: string[];
  aggregation?: SortSeriesType;
};

/**
 * How the rows (one per x-axis value) of a multi-series chart are ordered:
 * a `SortSeriesType` aggregates every numeric column in the row, while
 * `XAxisSortBySumOfColumns` only sums the named columns.
 */
export type XAxisSortSeries =
  | SortSeriesType
  | XAxisSortBySumOfColumns
  | XAxisSortByAxisValue;

/**
 * Orders rows by the raw x-axis value, case-sensitively, matching the
 * backend sort used when no series are pivoted.
 */
export type XAxisSortByAxisValue = { axisValue: true };

export function isXAxisSortByAxisValue(
  sort: XAxisSortSeries,
): sort is XAxisSortByAxisValue {
  return typeof sort === 'object' && 'axisValue' in sort;
}

export function isXAxisSortBySumOfColumns(
  sort: XAxisSortSeries,
): sort is XAxisSortBySumOfColumns {
  return typeof sort === 'object' && 'sumOfColumns' in sort;
}

export function sortRows(
  rows: DataRecord[],
  totalStackedValues: number[],
  xAxis: string,
  xAxisSortSeries: XAxisSortSeries,
  xAxisSortSeriesAscending: boolean,
  // hidden columns (sort-only and tooltip-only metrics) that an aggregate
  // sort must not count, unless the sort explicitly targets them
  excludedColumns: string[] = [],
) {
  const excluded = new Set(excludedColumns);
  const sumOfColumns = isXAxisSortBySumOfColumns(xAxisSortSeries)
    ? new Set(xAxisSortSeries.sumOfColumns)
    : undefined;
  const byAxisValue = isXAxisSortByAxisValue(xAxisSortSeries);
  const aggregation: SortSeriesType = byAxisValue
    ? SortSeriesType.Name
    : sumOfColumns
      ? ((xAxisSortSeries as XAxisSortBySumOfColumns).aggregation ??
        SortSeriesType.Sum)
      : (xAxisSortSeries as SortSeriesType);
  const sortedRows = rows.map((row, idx) => {
    let sortKey: DataRecordValue = '';
    let aggregate: number | undefined;
    let entries = 0;
    Object.entries(row).forEach(([key, value]) => {
      const isValueDefined = isDefined(value);
      if (key === xAxis) {
        sortKey = value;
      }
      if (
        aggregation === SortSeriesType.Name ||
        typeof value !== 'number' ||
        (sumOfColumns ? !sumOfColumns.has(key) : excluded.has(key))
      ) {
        return;
      }

      if (!(aggregation === SortSeriesType.Avg && !isValueDefined)) {
        entries += 1;
      }

      switch (aggregation) {
        case SortSeriesType.Avg:
        case SortSeriesType.Sum:
          if (aggregate === undefined) {
            aggregate = value;
          } else {
            aggregate += value;
          }
          break;
        case SortSeriesType.Min:
          aggregate =
            aggregate === undefined || (isValueDefined && value < aggregate)
              ? value
              : aggregate;
          break;
        case SortSeriesType.Max:
          aggregate =
            aggregate === undefined || (isValueDefined && value > aggregate)
              ? value
              : aggregate;
          break;
        default:
          break;
      }
    });
    if (
      aggregation === SortSeriesType.Avg &&
      entries > 0 &&
      aggregate !== undefined
    ) {
      aggregate /= entries;
    }

    const value =
      aggregation === SortSeriesType.Name
        ? typeof sortKey === 'string' && !byAxisValue
          ? sortKey.toLowerCase()
          : sortKey
        : aggregate;

    return {
      key: sortKey,
      value,
      row,
      totalStackedValue: totalStackedValues[idx],
    };
  });

  // Rows with no aggregate (every sorted column is NULL) stay last in both
  // directions, matching the ungrouped sort.
  const isMissing = (value: unknown) =>
    aggregation === SortSeriesType.Name
      ? byAxisValue && value === NULL_STRING
      : value === undefined || value === null;
  const measured = sortedRows.filter(({ value }) => !isMissing(value));
  const missing = sortedRows.filter(({ value }) => isMissing(value));

  return [
    ...orderBy(
      measured,
      ['value'],
      [xAxisSortSeriesAscending ? 'asc' : 'desc'],
    ),
    ...missing,
  ].map(({ row, totalStackedValue }) => ({ row, totalStackedValue }));
}

export function extractSeries(
  data: DataRecord[],
  opts: {
    fillNeighborValue?: number;
    xAxis?: string;
    extraMetricLabels?: string[];
    removeNulls?: boolean;
    stack?: StackType;
    totalStackedValues?: number[];
    isHorizontal?: boolean;
    sortSeriesType?: SortSeriesType;
    sortSeriesAscending?: boolean;
    xAxisSortSeries?: XAxisSortSeries;
    xAxisSortSeriesAscending?: boolean;
    xAxisType?: AxisType;
  } = {},
): [SeriesOption[], number[], number | undefined] {
  const {
    fillNeighborValue,
    xAxis = DTTM_ALIAS,
    extraMetricLabels = [],
    removeNulls = false,
    stack = false,
    totalStackedValues = [],
    isHorizontal = false,
    sortSeriesType,
    sortSeriesAscending,
    xAxisSortSeries,
    xAxisSortSeriesAscending,
    xAxisType,
  } = opts;
  if (data.length === 0) return [[], [], undefined];
  const rows: DataRecord[] = data.map(datum => {
    // Query results with integers beyond Number.MAX_SAFE_INTEGER are
    // parsed as native BigInt (see
    // packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
    // Normalize every metric value to Number here, before sorting/
    // aggregation (sortAndFilterSeries, sortRows) and stream-mode baseline
    // calculations (getBaselineSeriesForStream) run, so BigInt and Number
    // values can be combined without throwing (see #36401).
    const normalized: DataRecord = {};
    Object.keys(datum).forEach(key => {
      const value = datum[key];
      normalized[key] = typeof value === 'bigint' ? Number(value) : value;
    });
    normalized[xAxis] =
      datum[xAxis] === null && xAxisType === AxisType.Category
        ? NULL_STRING
        : normalized[xAxis];
    return normalized;
  });
  const sortedSeries = sortAndFilterSeries(
    rows,
    xAxis,
    extraMetricLabels,
    sortSeriesType,
    sortSeriesAscending,
  );
  const sortedRows =
    isDefined(xAxisSortSeries) && isDefined(xAxisSortSeriesAscending)
      ? sortRows(
          rows,
          totalStackedValues,
          xAxis,
          xAxisSortSeries!,
          xAxisSortSeriesAscending!,
          extraMetricLabels,
        )
      : rows.map((row, idx) => ({
          row,
          totalStackedValue: totalStackedValues[idx],
        }));

  let minPositiveValue: number | undefined;
  const finalSeries = sortedSeries.map(name => ({
    id: name,
    name,
    data: sortedRows
      .map(({ row, totalStackedValue }, idx) => {
        const currentValue = row[name];
        if (
          typeof currentValue === 'number' &&
          currentValue > 0 &&
          (minPositiveValue === undefined || minPositiveValue > currentValue)
        ) {
          minPositiveValue = currentValue;
        }
        // Neighbors are taken from the sorted rows: once the axis is
        // reordered, the rows next to this one on the chart are not the ones
        // next to it in the query result.
        const isNextToDefinedValue =
          isDefined(sortedRows[idx - 1]?.row[name]) ||
          isDefined(sortedRows[idx + 1]?.row[name]);
        const isFillNeighborValue =
          !isDefined(currentValue) &&
          isNextToDefinedValue &&
          fillNeighborValue !== undefined;
        let value: DataRecordValue | undefined = currentValue;
        if (isFillNeighborValue) {
          value = fillNeighborValue;
        } else if (
          stack === StackControlsValue.Expand &&
          totalStackedValue !== undefined
        ) {
          // Query results with integers beyond Number.MAX_SAFE_INTEGER are
          // parsed as native BigInt (see
          // packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
          // totalStackedValue is always a Number (extractDataTotalValues
          // normalizes it), so dividing a raw BigInt datum value by it
          // throws; normalize to Number first (see #36401).
          const numericValue =
            typeof value === 'bigint'
              ? Number(value)
              : ((value || 0) as number);
          value = numericValue / totalStackedValue;
        }
        return [row[xAxis], value];
      })
      .filter(obs => !removeNulls || (obs[0] !== null && obs[1] !== null))
      .map(obs => (isHorizontal ? [obs[1], obs[0]] : obs)),
  }));
  return [
    finalSeries,
    sortedRows.map(({ totalStackedValue }) => totalStackedValue),
    minPositiveValue,
  ];
}

export function formatSeriesName(
  name: DataRecordValue | undefined,
  {
    numberFormatter,
    timeFormatter,
    coltype,
  }: {
    numberFormatter?: ValueFormatter;
    timeFormatter?: TimeFormatter;
    coltype?: GenericDataType;
  } = {},
): string {
  if (name === undefined || name === null) {
    return NULL_STRING;
  }
  if (typeof name === 'boolean' || typeof name === 'bigint') {
    return name.toString();
  }
  if (name instanceof Date || coltype === GenericDataType.Temporal) {
    const normalizedName =
      typeof name === 'string' ? normalizeTimestamp(name) : name;
    const d =
      normalizedName instanceof Date
        ? normalizedName
        : new Date(normalizedName);

    return timeFormatter ? timeFormatter(d) : d.toISOString();
  }
  if (typeof name === 'number') {
    return numberFormatter ? numberFormatter(name) : name.toString();
  }
  return name;
}

export function applyHighlightOpacity(
  series: SeriesOption[],
  highlightedSeriesNames: string[],
  opacity: number,
): SeriesOption[] {
  type OpacityStyle = object & { opacity?: number };
  type HighlightableSeries = {
    name?: string | number;
    areaStyle?: OpacityStyle;
    itemStyle?: OpacityStyle;
    lineStyle?: OpacityStyle;
    emphasis?: {
      areaStyle?: OpacityStyle;
      itemStyle?: OpacityStyle;
      lineStyle?: OpacityStyle;
      focus?: string;
    };
  };
  const scaleStyleOpacity = (
    style: OpacityStyle | undefined,
    createIfMissing = true,
  ): (OpacityStyle & { opacity: number }) | undefined => {
    if (!style && !createIfMissing) {
      return undefined;
    }
    const currentOpacity =
      style && typeof style.opacity === 'number' ? style.opacity : 1;
    return {
      ...style,
      opacity: currentOpacity * opacity,
    };
  };

  return series.map(seriesOption => {
    const highlightableSeries = seriesOption as HighlightableSeries;
    const emphasis = highlightableSeries.emphasis ?? {};
    if (highlightedSeriesNames.includes(String(highlightableSeries.name))) {
      return {
        ...highlightableSeries,
        emphasis: { ...emphasis, focus: 'none' },
      } as SeriesOption;
    }

    const areaStyle = scaleStyleOpacity(highlightableSeries.areaStyle, false);
    const emphasisAreaStyle = scaleStyleOpacity(emphasis.areaStyle, false);
    return {
      ...highlightableSeries,
      ...(areaStyle && { areaStyle }),
      itemStyle: scaleStyleOpacity(highlightableSeries.itemStyle),
      lineStyle: scaleStyleOpacity(highlightableSeries.lineStyle),
      emphasis: {
        ...emphasis,
        ...(emphasisAreaStyle && { areaStyle: emphasisAreaStyle }),
        focus: 'none',
        itemStyle: scaleStyleOpacity(emphasis.itemStyle),
        lineStyle: scaleStyleOpacity(emphasis.lineStyle),
      },
    } as SeriesOption;
  });
}

export const getColtypesMapping = ({
  coltypes = [],
  colnames = [],
}: Pick<ChartDataResponseResult, 'coltypes' | 'colnames'>): Record<
  string,
  GenericDataType
> =>
  colnames.reduce(
    (accumulator, item, index) => ({ ...accumulator, [item]: coltypes[index] }),
    {},
  );

export function extractGroupbyLabel({
  datum = {},
  groupby,
  numberFormatter,
  timeFormatter,
  coltypeMapping = {},
}: {
  datum?: DataRecord;
  groupby?: string[] | null;
  numberFormatter?: NumberFormatter;
  timeFormatter?: TimeFormatter;
  coltypeMapping?: Record<string, GenericDataType>;
}): string {
  return ensureIsArray(groupby)
    .map(val =>
      formatSeriesName(datum[val], {
        numberFormatter,
        timeFormatter,
        ...(coltypeMapping[val] && { coltype: coltypeMapping[val] }),
      }),
    )
    .join(', ');
}

/**
 * ECharts `scrollDataIndex` is the legend entry index of the first visible
 * item. Dashboard state keeps the last scroll position across re-renders, so
 * clamp it when the legend has fewer entries after a data refresh.
 */
export function getLegendScrollDataIndex(
  legendIndex: number | undefined,
  legendItemCount: number,
): number {
  if (legendItemCount <= 0) {
    return 0;
  }
  return Math.min(Math.max(legendIndex ?? 0, 0), legendItemCount - 1);
}

// Rough width of a scroll legend's pager (two arrow buttons plus the
// "n/m" page counter), intentionally overestimated to avoid clipping.
const ESTIMATED_LEGEND_PAGER_WIDTH = 80;
const LEGEND_TOOLTIP_OFFSET = 8;

/**
 * Returns the pixel width a single legend item's text may use before it has
 * to be truncated, given the chart width. Reserves room for the legend icon
 * and its gap, the side gutter, the scroll pager and the All/Inverse selector,
 * so an item whose text fits this budget is never clipped by the legend's
 * own viewport. The result is capped at `maxWidth`.
 */
export function getLegendTextWidthBudget({
  chartWidth,
  maxWidth,
  showSelectors = true,
  type,
}: {
  chartWidth: number;
  maxWidth: number;
  showSelectors?: boolean;
  type: LegendType;
}): number {
  let available =
    chartWidth -
    LEGEND_HORIZONTAL_SIDE_GUTTER -
    DEFAULT_LEGEND_ICON_WIDTH -
    LEGEND_ICON_LABEL_GAP;
  if (type === LegendType.Scroll) {
    available -= ESTIMATED_LEGEND_PAGER_WIDTH;
  }
  if (showSelectors) {
    available -= ESTIMATED_LEGEND_SELECTOR_WIDTH + LEGEND_SELECTOR_GAP;
  }
  return Math.floor(Math.max(0, Math.min(available, maxWidth)));
}

/**
 * Legend tooltip that reveals the full name of an item whose text ECharts
 * truncated at `maxTextWidth`. Items that fit get no tooltip (an empty
 * formatter result hides it). The tooltip is placed above the hovered item,
 * or below it when there is no room above, and long names wrap instead of
 * running off-screen. Chart-level tooltip settings such as `appendToBody` and
 * `confine` still apply, keeping it inside the viewport.
 */
export function getTruncatedLegendTooltip(
  maxTextWidth: number,
  theme: SupersetTheme,
): NonNullable<LegendComponentOption['tooltip']> {
  return {
    show: true,
    extraCssText: [
      'max-width: min(400px, 90vw);',
      'white-space: normal;',
      'overflow-wrap: anywhere;',
    ].join(' '),
    position: (point, _params, _el, rect, size) => {
      const [tooltipWidth, tooltipHeight] = size.contentSize;
      const itemRect = rect ?? {
        x: point[0],
        y: point[1],
        width: 0,
        height: 0,
      };
      const x = Math.min(
        Math.max(itemRect.x + itemRect.width / 2 - tooltipWidth / 2, 0),
        Math.max(size.viewSize[0] - tooltipWidth, 0),
      );
      const above = itemRect.y - tooltipHeight - LEGEND_TOOLTIP_OFFSET;
      const y =
        above >= 0
          ? above
          : itemRect.y + itemRect.height + LEGEND_TOOLTIP_OFFSET;
      return [x, y];
    },
    formatter: ({ name }: { name: string }) =>
      measureTextWidth(name, theme) > maxTextWidth ? escape(name) : '',
  };
}

export function getLegendProps(
  type: LegendType,
  orientation: LegendOrientation,
  show: boolean,
  theme: SupersetTheme,
  showSelectorLegend = true,
  zoomable = false,
  legendState?: LegendState,
  padding?: LegendPaddingType,
  /**
   * Opt-in: truncate every legend item's text at this pixel width (any
   * orientation) and show the full name in a tooltip when hovering an item
   * that was actually truncated. Callers that omit it keep the default legend
   * behavior. Use `getLegendTextWidthBudget` to derive a value that leaves
   * room for the legend icon, gaps, pager and selector buttons.
   */
  maxLegendTextWidth?: number,
): LegendComponentOption {
  // `animation` is read by ECharts but missing from its legend option type
  const legend: LegendComponentOption & { animation?: boolean } = {
    orient: [LegendOrientation.Top, LegendOrientation.Bottom].includes(
      orientation,
    )
      ? 'horizontal'
      : 'vertical',
    show,
    type,
    ...(type === LegendType.Scroll
      ? {
          // A scrolling legend is rebuilt from its first page on every re-render
          // and then animated back to `scrollDataIndex`, which reads as the legend
          // sliding away and returning. Turning the animation off makes it render
          // on the right page to begin with.
          animation: false,
        }
      : {}),
    selected: legendState ?? {},
    // `selector: false` omits the All/Inv group from legend layout.
    // The shorthand lets ECharts fill button titles from the chart locale.
    selector: showSelectorLegend ? ['all', 'inverse'] : false,
    selectorLabel: {
      fontFamily: theme.fontFamily,
      fontSize: theme.fontSizeSM,
      color: theme.colorText,
      borderColor: theme.colorBorder,
    },
  };
  const MIN_LEGEND_WIDTH = 0;
  const MARGIN_GUTTER = 45;
  const getLegendWidth = (paddingWidth: number) =>
    Math.max(paddingWidth - MARGIN_GUTTER, MIN_LEGEND_WIDTH);

  // Applies the opt-in text truncation, never wider than `limit` (the space a
  // vertical legend already has from its padding).
  const applyTextTruncation = (limit?: number) => {
    if (maxLegendTextWidth === undefined || maxLegendTextWidth <= 0) {
      return;
    }
    const width =
      limit === undefined
        ? maxLegendTextWidth
        : Math.min(maxLegendTextWidth, limit);
    legend.textStyle = { overflow: 'truncate', width };
    legend.tooltip = getTruncatedLegendTooltip(width, theme);
  };

  switch (orientation) {
    case LegendOrientation.Left:
      legend.left = 0;
      if (padding?.left) {
        legend.textStyle = {
          overflow: 'truncate',
          width: getLegendWidth(padding.left),
        };
        applyTextTruncation(getLegendWidth(padding.left));
      } else {
        applyTextTruncation();
      }
      break;
    case LegendOrientation.Right:
      legend.right = 0;
      legend.top = zoomable ? TIMESERIES_CONSTANTS.legendRightTopOffset : 0;
      if (padding?.right) {
        legend.textStyle = {
          overflow: 'truncate',
          width: getLegendWidth(padding.right),
        };
        applyTextTruncation(getLegendWidth(padding.right));
      } else {
        applyTextTruncation();
      }
      break;
    case LegendOrientation.Bottom:
      legend.bottom = 0;
      if (padding?.left) {
        legend.left = padding.left;
      }
      if (type === LegendType.Plain) {
        legend.right = 0;
      }
      applyTextTruncation();
      break;
    case LegendOrientation.Top:
      legend.top = 0;
      legend.right = zoomable ? TIMESERIES_CONSTANTS.legendTopRightOffset : 0;
      if (type === LegendType.Plain && padding?.left) {
        legend.left = padding.left;
      }
      applyTextTruncation();
      break;
    default:
      legend.top = 0;
      legend.right = zoomable ? TIMESERIES_CONSTANTS.legendTopRightOffset : 0;
      break;
  }
  return legend;
}

export function getChartPadding(
  show: boolean,
  orientation: LegendOrientation,
  margin?: string | number | null,
  padding?: LegendPaddingType,
  isHorizontal?: boolean,
): {
  bottom: number;
  left: number;
  right: number;
  top: number;
} {
  let legendMargin;
  if (!show) {
    legendMargin = 0;
  } else if (
    margin === null ||
    margin === undefined ||
    typeof margin === 'string'
  ) {
    legendMargin = defaultLegendPadding[orientation];
  } else {
    legendMargin = margin;
  }

  const { bottom = 0, left = 0, right = 0, top = 0 } = padding || {};

  if (isHorizontal) {
    return {
      left:
        left + (orientation === LegendOrientation.Bottom ? legendMargin : 0),
      right:
        right + (orientation === LegendOrientation.Right ? legendMargin : 0),
      top: top + (orientation === LegendOrientation.Top ? legendMargin : 0),
      bottom:
        bottom + (orientation === LegendOrientation.Left ? legendMargin : 0),
    };
  }

  return {
    left: left + (orientation === LegendOrientation.Left ? legendMargin : 0),
    right: right + (orientation === LegendOrientation.Right ? legendMargin : 0),
    top: top + (orientation === LegendOrientation.Top ? legendMargin : 0),
    bottom:
      bottom + (orientation === LegendOrientation.Bottom ? legendMargin : 0),
  };
}

export function dedupSeries(series: SeriesOption[]): SeriesOption[] {
  const counter = new Map<string, number>();
  return series.map(row => {
    let { id } = row;
    if (id === undefined) return row;
    id = String(id);
    const count = counter.get(id) || 0;
    const suffix = count > 0 ? ` (${count})` : '';
    counter.set(id, count + 1);
    return {
      ...row,
      id: `${id}${suffix}`,
    };
  });
}

export function sanitizeHtml(text: string): string {
  return format.encodeHTML(text);
}

/**
 * Map a metric value to a marker diameter such that the marker's *area*
 * (not its diameter) scales linearly with the value between the smallest
 * and largest observed values. Area-based scaling avoids the perceptual
 * exaggeration that diameter-linear scaling causes, where a 2x value
 * renders as a 4x area.
 *
 * @param value - the metric value for this data point
 * @param valueExtent - [min, max] of the metric across all data points
 * @param sizeRange - [min, max] marker diameter in pixels
 */
export function getAreaScaledSymbolSize(
  value: number,
  valueExtent: [number, number],
  sizeRange: [number, number],
): number {
  const [minValue, maxValue] = valueExtent;
  const [minSize, maxSize] = sizeRange;
  if (!Number.isFinite(value) || maxValue === minValue) {
    // single-valued or invalid data: use the diameter whose area is the
    // midpoint of the configured area range
    return Math.sqrt((minSize ** 2 + maxSize ** 2) / 2);
  }
  const ratio = Math.min(
    Math.max((value - minValue) / (maxValue - minValue), 0),
    1,
  );
  return Math.sqrt(minSize ** 2 + ratio * (maxSize ** 2 - minSize ** 2));
}

export function getAxisType(
  stack: StackType,
  forceCategorical?: boolean,
  dataType?: GenericDataType,
  seriesType?: EchartsTimeseriesSeriesType,
): AxisType {
  if (forceCategorical) {
    return AxisType.Category;
  }
  if (dataType === GenericDataType.Temporal) {
    return AxisType.Time;
  }
  if (
    dataType === GenericDataType.Numeric &&
    !stack &&
    seriesType !== EchartsTimeseriesSeriesType.Bar
  ) {
    return AxisType.Value;
  }
  return AxisType.Category;
}

/**
 * Bucket timestamps a temporal axis should tick on, or undefined to let ECharts
 * choose.
 *
 * ECharts generates time ticks from a calendar ladder with no week unit, so for
 * weekly data it steps days from the 1st of each month instead: labels drift
 * across weekdays and snap to month starts (#17226). Coarser grains already land
 * on their data and keep ECharts' calendar-nice labels.
 */
export function getTemporalTickValues(
  data: DataRecord[],
  xAxisLabel: string,
  xAxisType: AxisType,
  timeGrain?: string,
): number[] | undefined {
  if (
    xAxisType !== AxisType.Time ||
    !timeGrain ||
    !WEEKLY_TIME_GRAINS.has(timeGrain)
  ) {
    return undefined;
  }
  const values = new Set<number>();
  data.forEach(row => {
    const timestamp = coerceTemporalMs(row[xAxisLabel]);
    if (Number.isFinite(timestamp)) {
      values.add(timestamp);
    }
  });
  return values.size ? [...values].sort((a, b) => a - b) : undefined;
}

/**
 * Weekly grains: pin the ticks to the buckets ECharts would otherwise miss.
 * A timeseries annotation contributes its own timestamps and widens the axis
 * past the buckets, and ECharts clips pinned ticks to the extent, so that
 * span would render bare — leave those charts on ECharts' own ticks.
 */
export function resolveTemporalTickValues(
  data: DataRecord[],
  xAxisLabel: string,
  xAxisType: AxisType,
  timeGrain: string | undefined,
  annotationLayers: AnnotationLayer[],
): number[] | undefined {
  const hasTimeseriesAnnotation = annotationLayers.some(
    layer => layer.show && isTimeseriesAnnotationLayer(layer),
  );
  return hasTimeseriesAnnotation
    ? undefined
    : getTemporalTickValues(data, xAxisLabel, xAxisType, timeGrain);
}

// Unlike axisLabel, axisTick has no overlap-based thinning, so pinning it to
// every bucket combs a long weekly range. Downsample evenly, keeping ends.
const MAX_PINNED_AXIS_TICKS = 60;

export function capTickMarks(
  values: number[],
  maxTicks: number = MAX_PINNED_AXIS_TICKS,
): number[] {
  if (values.length <= maxTicks) {
    return values;
  }
  const step = Math.ceil(values.length / maxTicks);
  const capped = values.filter((_, index) => index % step === 0);
  const last = values[values.length - 1];
  if (capped[capped.length - 1] !== last) {
    capped.push(last);
  }
  return capped;
}

const WEEK_MS = 7 * 24 * 3600 * 1000;

/**
 * Whether the first and last labels of a bar chart's time axis fit centered
 * under their bars. ECharts only pads a bar axis by half a bucket on each
 * side, so a centered boundary label stays inside the plot only when it is no
 * wider than one bucket. On a denser axis (e.g. a few months of daily bars)
 * the edge alignment is still needed to keep the first and last dates from
 * being clipped (#39899).
 */
export function boundaryLabelsFitUnderBars(
  [domainMin, domainMax]: [number | undefined, number | undefined],
  timeGrain: string | undefined,
  plotWidthPx: number,
  boundaryFormatter: TimeFormatter | StringConstructor,
): boolean {
  const bucketMs =
    timeGrain && WEEKLY_TIME_GRAINS.has(timeGrain)
      ? WEEK_MS
      : TIMEGRAIN_TO_TIMESTAMP[
          timeGrain as keyof typeof TIMEGRAIN_TO_TIMESTAMP
        ];
  if (domainMin === undefined || domainMax === undefined || !bucketMs) {
    return false;
  }
  const bucketPx =
    (plotWidthPx * bucketMs) / (domainMax - domainMin + bucketMs);
  return [domainMin, domainMax].every(
    value =>
      boundaryFormatter(value).length *
        TIMESERIES_CONSTANTS.xAxisLabelCharWidthPx <=
      bucketPx,
  );
}

/**
 * axisLabel/axisTick fragment for a temporal x-axis, shared by Timeseries and
 * MixedTimeseries. When temporalTickValues pins the axis to weekly buckets,
 * axisTick.customValues (what splitLine/gridlines follow) is downsampled to
 * avoid combing a long weekly range. axisLabel.customValues (what hideOverlap
 * thins from) uses the same capped set on a non-zoomable, non-"All" axis, so
 * a label surviving hideOverlap thinning always lands on a real tick and
 * gridline rather than a capped-away bucket.
 *
 * On a zoomable axis, axisLabel uses the full set instead — zooming lets the
 * user reach any bucket, but customValues never recomputes on dataZoom, so a
 * capped set there would freeze the visible labels to the pre-zoom subset.
 * axisTick deliberately stays capped in that case; hideOverlap keeps thinning
 * the (uncapped) labels dynamically, so gridlines don't need to track them
 * 1:1, and a full weekly gridline set on a long zoomable range is its own
 * source of clutter.
 *
 * When the user picks "All" (interval === 0), the tradeoff is different:
 * every label is meant to be shown, so a label landing on a capped-away tick
 * with no matching gridline would defeat the point. axisTick uncaps to match
 * axisLabel in that case, on both zoomable and non-zoomable axes.
 */
export function getTemporalAxisTickConfig(
  temporalTickValues: number[] | undefined,
  showMaxLabel: boolean,
  xAxisType: AxisType,
  xAxisLabelRotation: number,
  xAxisLabelInterval: number | string | undefined,
  formatter: unknown,
  isHorizontal: boolean = false,
  zoomable: boolean = false,
  centerBoundaryLabels: boolean = false,
): {
  axisLabel: Record<string, unknown>;
  axisTick?: { customValues: number[] };
} {
  const cappedTickValues = temporalTickValues
    ? capTickMarks(temporalTickValues)
    : undefined;
  // When the user picks "All" (interval === 0), they want every label shown.
  // Disable hideOverlap so ECharts never drops a label, and pin customValues
  // to the full tick set so each label lands on a real gridline.
  const showAllLabels = xAxisLabelInterval === 0;
  // On a zoomable axis the full set is already used; for "All" we also bypass
  // the cap so every tick gets a label rather than the 60-mark subset.
  const labelCustomValues =
    zoomable || showAllLabels ? temporalTickValues : cappedTickValues;
  const tickCustomValues = showAllLabels
    ? temporalTickValues
    : cappedTickValues;

  return {
    axisLabel: {
      // Pinned ticks label every bucket, which does crowd, so thinning
      // wins there unless the user asked for every label.
      hideOverlap:
        !showAllLabels &&
        (!!temporalTickValues ||
          (showMaxLabel
            ? false
            : !(xAxisType === AxisType.Time && xAxisLabelRotation !== 0))),
      formatter,
      rotate: xAxisLabelRotation,
      // ECharts only honors axisLabel.interval on category axes. A time axis
      // ignores it, so the "All" setting relies on showAllLabels disabling
      // hideOverlap above rather than on interval: 0 here.
      interval: xAxisLabelInterval,
      // Force the boundary labels so the first and last dates stay visible:
      // hideOverlap can hide the last label, and a min date that falls
      // between "nice" ticks otherwise renders no beginning label. Applied
      // for pinned axes too — showMaxLabel only shields its immediate
      // neighbour, so a farther label on a crowded weekly axis can still be
      // dropped, but that's strictly better than no shielding at all.
      ...(showMaxLabel && {
        showMaxLabel: true,
        showMinLabel: true,
      }),
      // The alignments assume the axis runs along the bottom; a horizontal
      // chart puts this axis on the side, where they misplace the labels.
      // They also keep a line's edge points from clipping a centered label,
      // but bars wide enough to hold it (see boundaryLabelsFitUnderBars) leave
      // room, so there they would only pull the labels off their bars.
      ...(showMaxLabel &&
        !isHorizontal &&
        !centerBoundaryLabels && {
          alignMaxLabel: 'right',
          alignMinLabel: 'left',
        }),
      ...(labelCustomValues && { customValues: labelCustomValues }),
    },
    ...(tickCustomValues && { axisTick: { customValues: tickCustomValues } }),
  };
}

export function getOverMaxHiddenFormatter(
  config: {
    max?: number;
    formatter?: ValueFormatter;
  } = {},
) {
  const { max, formatter } = config;
  // Only apply this logic if there's a MAX set in the controls
  const shouldHideIfOverMax = !!max || max === 0;

  return new NumberFormatter({
    formatFunc: value =>
      `${
        shouldHideIfOverMax && value > max
          ? ''
          : formatter?.format(value) || value
      }`,
    id: NumberFormats.OVER_MAX_HIDDEN,
  });
}

export function calculateLowerLogTick(minPositiveValue: number) {
  const logBase10 = Math.floor(Math.log10(minPositiveValue));
  return Math.pow(10, logBase10);
}

type BoundsType = {
  min?: number | 'dataMin';
  max?: number | 'dataMax';
  scale?: true;
};

export function getMinAndMaxFromBounds(
  axisType: AxisType,
  truncateAxis: boolean,
  min?: number,
  max?: number,
  seriesType?: EchartsTimeseriesSeriesType,
): BoundsType | {} {
  if (axisType === AxisType.Value && truncateAxis) {
    const ret: BoundsType = {};
    if (seriesType === EchartsTimeseriesSeriesType.Bar) {
      ret.scale = true;
    }
    if (min !== undefined) {
      ret.min = min;
    } else if (seriesType !== EchartsTimeseriesSeriesType.Bar) {
      ret.min = 'dataMin';
    }
    if (max !== undefined) {
      ret.max = max;
    } else if (seriesType !== EchartsTimeseriesSeriesType.Bar) {
      ret.max = 'dataMax';
    }
    return ret;
  }
  return {};
}

/**
 * Returns the stackId used in stacked series.
 * It will return the defaultId if the chart is not using time comparison.
 * If time comparison is used, it will return the time comparison value as the stackId
 * if the name includes the time comparison value.
 *
 * @param {string} defaultId The default stackId.
 * @param {string[]} timeCompare The time comparison values.
 * @param {string | number} name The name of the serie.
 *
 * @returns {string} The stackId.
 */
export function getTimeCompareStackId(
  defaultId: string,
  timeCompare: string[],
  name?: string | number,
): string {
  if (isEmpty(timeCompare)) {
    return defaultId;
  }
  // Each timeCompare is its own stack so it doesn't stack on top of original ones
  return (
    timeCompare.find(value => {
      if (typeof name === 'string') {
        // offset is represented as <offset>, group by list
        return (
          name.includes(`${value},`) ||
          // offset is represented as <metric>__<offset>
          name.includes(`__${value}`)
        );
      }
      return name?.toString().includes(value);
    }) || defaultId
  );
}

const TOOLTIP_SERIES_KEY = 'seriesId';

// Clamped points carry their source number on `originalValue`, while readers
// sorting by metric also receive plain tuples and wrapped points.
const getTooltipSortValue = (datum: unknown, yIndex: number): number => {
  if (!datum || typeof datum !== 'object') {
    return 0;
  }
  const { data, value } = datum as { data?: unknown; value?: unknown };
  if (data && typeof data === 'object' && !Array.isArray(data)) {
    const { originalValue } = data as { originalValue?: unknown };
    if (typeof originalValue === 'number' && Number.isFinite(originalValue)) {
      return originalValue;
    }
  }
  const tuple = Array.isArray(data) ? data : value;
  const numericValue = Array.isArray(tuple) ? tuple[yIndex] : tuple;
  return typeof numericValue === 'number' ? numericValue : 0;
};

export function extractTooltipKeys(
  forecastValue: any[],
  yIndex: number,
  richTooltip?: boolean,
  tooltipSortByMetric?: boolean,
): string[] {
  if (richTooltip && tooltipSortByMetric) {
    return forecastValue
      .slice()
      .sort(
        (a, b) =>
          getTooltipSortValue(b, yIndex) - getTooltipSortValue(a, yIndex),
      )
      .map(value => value[TOOLTIP_SERIES_KEY]);
  }
  if (richTooltip) {
    return forecastValue.map(s => s[TOOLTIP_SERIES_KEY]);
  }
  return [forecastValue[0][TOOLTIP_SERIES_KEY]];
}

export function groupData(data: DataRecord[], by?: string | null) {
  const seriesMap: Map<DataRecordValue | undefined, DataRecord[]> = new Map();
  if (by) {
    data.forEach(datum => {
      const value = seriesMap.get(datum[by]);
      if (value) {
        value.push(datum);
      } else {
        seriesMap.set(datum[by], [datum]);
      }
    });
  } else {
    seriesMap.set(undefined, data);
  }
  return seriesMap;
}

/**
 * Dash patterns for derived (time comparison) series, picked by offset so
 * each comparison is told apart. Each array is [dash length, gap length],
 * sized to stay visible at the default line width.
 */
export const DERIVED_SERIES_DASH_PATTERNS: (
  | [number, number]
  | 'dashed'
  | 'dotted'
)[] = [
  'dashed',
  'dotted',
  [6, 15], // narrow dashed
  [2, 10], // wide dotted
  [20, 3], // wide dashed
];

/**
 * Returns a stable 1-based index for a time offset, assigning the next index
 * the first time an offset is seen. `offsetIndexes` is shared across calls so
 * one offset keeps one index across every series (and query) of a chart.
 */
export function getDerivedSeriesPatternIndex(
  offsetIndexes: Record<string, number>,
  offset: string,
): number {
  if (!offsetIndexes[offset]) {
    offsetIndexes[offset] = Object.keys(offsetIndexes).length + 1;
  }
  return offsetIndexes[offset];
}

/** Whether a pattern reads as dashes or as dots: its dash is longer than 2px. */
const getPatternFamily = (
  pattern: (typeof DERIVED_SERIES_DASH_PATTERNS)[number],
): SeriesLineType => {
  if (typeof pattern === 'string') return pattern;
  return pattern[0] > 2 ? 'dashed' : 'dotted';
};

/**
 * The dash pattern for a derived series with the given pattern index.
 * `takenLineTypes` are the line styles the chart's author gave to series of
 * their own choice. A time comparison never gets one of them, and gets the
 * patterns that look like one of them last, so it is told apart from those
 * series. Without them, the patterns are handed out in their listed order.
 */
export function getDerivedSeriesDashPattern(
  patternIndex: number,
  takenLineTypes: readonly SeriesLineType[] = [],
): (typeof DERIVED_SERIES_DASH_PATTERNS)[number] {
  if (takenLineTypes.length === 0) {
    return DERIVED_SERIES_DASH_PATTERNS[
      patternIndex % DERIVED_SERIES_DASH_PATTERNS.length
    ];
  }
  // Pattern indexes start at 1, so this is the order the patterns are used in.
  const [first, ...rest] = DERIVED_SERIES_DASH_PATTERNS;
  const free = [...rest, first].filter(
    pattern => typeof pattern !== 'string' || !takenLineTypes.includes(pattern),
  );
  const isAlike = (pattern: (typeof free)[number]) =>
    takenLineTypes.includes(getPatternFamily(pattern));
  const patterns = [
    ...free.filter(pattern => !isAlike(pattern)),
    ...free.filter(isAlike),
  ];
  const position = (patternIndex - 1) % patterns.length;
  return patterns[position < 0 ? position + patterns.length : position];
}

/** The line styles an author can give to a series. */
export type SeriesLineType = 'dashed' | 'dotted';

/**
 * Returns a lookup from a series' legend name to the line style its author
 * chose, and the styles that are in use. A series in both lists is dashed.
 */
export function getSeriesLineTypes(
  dashedSeries: unknown,
  dottedSeries: unknown,
): {
  getLineType: (name: string) => SeriesLineType | undefined;
  takenLineTypes: SeriesLineType[];
} {
  const names = (value: unknown) =>
    new Set(
      (Array.isArray(value) ? value : []).filter(
        (name): name is string => typeof name === 'string',
      ),
    );
  const dashed = names(dashedSeries);
  const dotted = names(dottedSeries);
  const takenLineTypes: SeriesLineType[] = [];
  if (dashed.size > 0) takenLineTypes.push('dashed');
  if (dotted.size > 0) takenLineTypes.push('dotted');
  return {
    getLineType: name => {
      if (dashed.has(name)) return 'dashed';
      if (dotted.has(name)) return 'dotted';
      return undefined;
    },
    takenLineTypes,
  };
}
